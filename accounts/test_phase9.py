"""Phase 9: school/child boundaries and safe approval workflows."""

from datetime import date, timedelta
from decimal import Decimal
import tempfile
import os
from pathlib import Path

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from academics.models import AcademicYear, ClassLevel, Stream, Subject
from accounts.models import (
    ParentConversation, ParentLeaveRequest, ParentMessage, ParentNotificationRead,
    ParentProfileChangeRequest, SchoolCalendarEvent, SchoolMembership,
)
from attendance.models import StudentAttendance
from communications.models import ParentSMSConsent
from exams.models import Exam, ExamResult, ExamType
from homework.models import Homework
from schools.models import SchoolProfile
from schools.tenancy import school_context
from students.models import ParentGuardian, Student


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class ParentSelfServiceTests(TestCase):
    def setUp(self):
        self.test_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.test_media.cleanup)
        media_override = override_settings(MEDIA_ROOT=self.test_media.name)
        media_override.enable()
        self.addCleanup(media_override.disable)
        self.school = SchoolProfile.objects.create(name="Lakeview Academy", motto="Learning together")
        self.other_school = SchoolProfile.objects.create(name="Hilltop School")
        self.parent_user = User.objects.create_user(username="lake_parent", password="test-pass-2026")
        self.staff_user = User.objects.create_user(username="lake_staff", password="test-pass-2026")
        self.outsider = User.objects.create_user(username="hill_parent", password="test-pass-2026")
        for school, user, role in ((self.school, self.parent_user, "parent"),
                                   (self.school, self.staff_user, "admin"),
                                   (self.other_school, self.outsider, "parent")):
            SchoolMembership.objects.create(school=school, user=user, role=role)
        with school_context(self.school.pk):
            self.class_one = ClassLevel.objects.create(name="Form One")
            self.class_two = ClassLevel.objects.create(name="Form Two", order=2)
            self.stream_a = Stream.objects.create(class_level=self.class_one, name="A")
            self.stream_b = Stream.objects.create(class_level=self.class_one, name="B")
            self.parent = ParentGuardian.objects.create(user=self.parent_user, full_name="Mary Parent", phone="0712345678")
            self.child = Student.objects.create(
                admission_number="LA001", first_name="Alice", last_name="Student",
                gender="female", parent_guardian=self.parent, class_level=self.class_one, stream=self.stream_a,
            )
            self.year = AcademicYear.objects.create(
                name="2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            )
            self.exam_type = ExamType.objects.create(name="End term")
            self.subject = Subject.objects.create(name="Math", code="MATH")
            self.exam = Exam.objects.create(name="Mid-term", exam_type=self.exam_type,
                                             academic_year=self.year, class_level=self.class_one, status="draft")
            ExamResult.objects.create(exam=self.exam, student=self.child, subject=self.subject, marks=Decimal("95"))
        with school_context(self.other_school.pk):
            self.other_class = ClassLevel.objects.create(name="Form One")
            self.other_parent = ParentGuardian.objects.create(user=self.outsider, full_name="Hill Parent", phone="0712345679")
            self.other_child = Student.objects.create(admission_number="HI001", first_name="Hill", last_name="Child",
                                                       gender="male", class_level=self.other_class, parent_guardian=self.other_parent)

    def test_messaging_is_private_and_school_staff_can_reply(self):
        self.client.force_login(self.parent_user)
        create = self.client.post(reverse("parent_conversation_create"), {
            "student": self.child.pk, "subject": "My child", "body": "Can we discuss school?",
        })
        self.assertEqual(create.status_code, 302)
        thread = ParentConversation.all_objects.get(parent=self.parent)
        self.assertEqual(ParentMessage.all_objects.filter(conversation=thread).count(), 1)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("parent_conversation_detail", args=[thread.pk])).status_code, 404)
        self.client.force_login(self.parent_user)
        forged = self.client.post(reverse("parent_conversation_create"), {
            "student": self.other_child.pk, "subject": "Forged", "body": "Try wrong school",
        })
        self.assertEqual(forged.status_code, 200)
        self.assertEqual(ParentConversation.all_objects.filter(parent=self.parent).count(), 1)
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.post(reverse("staff_parent_thread", args=[thread.pk]), {
            "body": "Please visit the office.",
        }).status_code, 302)
        self.client.force_login(self.parent_user)
        self.assertContains(self.client.get(reverse("parent_conversation_detail", args=[thread.pk])), "Please visit the office.")
        self.assertContains(self.client.get(reverse("parent_notifications")), "School replied to your message")

    def test_admin_sidebar_shows_school_inbox_not_parent_only_links(self):
        self.client.force_login(self.staff_user)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'href="/parents/inbox/"')
        self.assertContains(dashboard, 'href="/parents/requests/"')
        self.assertContains(dashboard, 'href="/parents/calendar/"')
        self.assertNotContains(dashboard, 'href="/parent-portal/messages/"')
        self.assertNotContains(dashboard, 'href="/parent-portal/profile/"')
        self.assertNotContains(dashboard, 'href="/parent-portal/"')
        self.assertRedirects(self.client.get(reverse("parent_portal_home")), reverse("staff_parent_inbox"))
        self.assertEqual(self.client.get(reverse("staff_parent_inbox")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff_parent_requests")).status_code, 200)
        self.assertEqual(self.client.get(reverse("staff_calendar")).status_code, 200)

        self.client.force_login(self.parent_user)
        parent_page = self.client.get(reverse("parent_portal_home"))
        self.assertEqual(parent_page.status_code, 200)
        self.assertContains(parent_page, 'href="/parent-portal/messages/"')
        self.assertNotContains(parent_page, 'href="/parents/inbox/"')

    def test_superuser_can_open_selected_school_inbox_without_parent_profile(self):
        superuser = User.objects.create_superuser(
            username="worldlink_control", password="test-pass-2026",
            email="platform@example.test",
        )
        self.client.force_login(superuser)
        session = self.client.session
        session["schoollink_school_id"] = self.school.pk
        session.save()
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'href="/parents/inbox/"')
        self.assertNotContains(dashboard, 'href="/parent-portal/messages/"')
        self.assertRedirects(self.client.get(reverse("parent_portal_home")), reverse("staff_parent_inbox"))
        self.assertEqual(self.client.get(reverse("staff_parent_inbox")).status_code, 200)

    def test_unlinked_parent_does_not_receive_broken_parent_portal_links(self):
        unlinked = User.objects.create_user(username="lake_unlinked_parent", password="test-pass-2026")
        SchoolMembership.objects.update_or_create(
            user=unlinked, school=self.school,
            defaults={"role": "parent", "is_active": True},
        )
        self.client.force_login(unlinked)
        self.assertEqual(self.client.get(reverse("parent_portal_home")).status_code, 404)

    def test_other_family_cannot_read_threads_within_same_school(self):
        with school_context(self.school.pk):
            another_user = User.objects.create_user(username="another_lake_parent", password="test-pass-2026")
            SchoolMembership.objects.update_or_create(
                school=self.school, user=another_user,
                defaults={"role": "parent", "is_active": True},
            )
            another_parent = ParentGuardian.objects.create(user=another_user, full_name="Another Parent", phone="0712345680")
            another_child = Student.objects.create(
                admission_number="LA002", first_name="Second", last_name="Child",
                gender="male", parent_guardian=another_parent, class_level=self.class_one,
                stream=self.stream_a,
            )
        self.client.force_login(self.parent_user)
        self.assertEqual(self.client.post(reverse("parent_conversation_create"), {
            "student": self.child.pk, "subject": "Confidential family message", "body": "For Alice only",
        }).status_code, 302)
        conversation = ParentConversation.all_objects.get(parent=self.parent)
        self.client.force_login(another_user)
        self.assertNotContains(self.client.get(reverse("parent_conversations")), "Confidential family message")
        self.assertEqual(self.client.get(reverse("parent_conversation_detail", args=[conversation.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("parent_leave_requests"), {
            "student": self.child.pk,
            "start_date": str(timezone.localdate() + timedelta(days=1)),
            "end_date": str(timezone.localdate() + timedelta(days=2)),
            "reason": "Attempt to request leave for another family's child",
        }).status_code, 200)
        self.assertEqual(ParentLeaveRequest.all_objects.count(), 0)
        self.assertEqual(another_child.parent_guardian_id, another_parent.pk)

    def test_profile_change_requires_review_and_resets_sms_consent_when_phone_changes(self):
        with school_context(self.school.pk):
            ParentSMSConsent.objects.create(parent=self.parent, has_consented=True, source="Signed at school")
        self.client.force_login(self.parent_user)
        response = self.client.post(reverse("parent_profile_requests"), {
            "phone": "+255712345678", "alternative_phone": "", "email": "mary@example.com", "address": "New address",
        })
        self.assertEqual(response.status_code, 302)
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.phone, "0712345678")
        change = ParentProfileChangeRequest.all_objects.get(parent=self.parent)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.post(reverse("staff_review_profile_request", args=[change.pk]), {
            "decision": "approved",
        }).status_code, 403)
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.post(reverse("staff_review_profile_request", args=[change.pk]), {
            "decision": "approved", "review_note": "Verified by office",
        }).status_code, 302)
        self.parent.refresh_from_db()
        self.assertEqual(self.parent.phone, "+255712345678")
        self.assertEqual(self.parent.email, "mary@example.com")
        self.assertFalse(ParentSMSConsent.all_objects.get(parent=self.parent).has_consented)

    def test_leave_request_approval_never_mutates_attendance(self):
        self.client.force_login(self.parent_user)
        start = timezone.localdate() + timedelta(days=1)
        end = start + timedelta(days=2)
        forged = self.client.post(reverse("parent_leave_requests"), {
            "student": self.other_child.pk, "start_date": str(start), "end_date": str(end), "reason": "Not my child",
        })
        self.assertEqual(forged.status_code, 200)
        self.assertEqual(ParentLeaveRequest.all_objects.count(), 0)
        self.assertEqual(self.client.post(reverse("parent_leave_requests"), {
            "student": self.child.pk, "start_date": str(start), "end_date": str(end), "reason": "Doctor visit",
        }).status_code, 302)
        leave = ParentLeaveRequest.all_objects.get(parent=self.parent)
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.post(reverse("staff_review_leave_request", args=[leave.pk]), {
            "decision": "approved",
        }).status_code, 302)
        leave.refresh_from_db()
        self.assertEqual(leave.status, "approved")
        self.assertEqual(StudentAttendance.all_objects.filter(student=self.child).count(), 0)

    def test_homework_and_calendar_respect_school_class_stream_and_publishing(self):
        with school_context(self.school.pk):
            visible = Homework.objects.create(title="Class A work", description="Exercises", academic_year=self.year,
                                              class_level=self.class_one, stream=self.stream_a, subject=self.subject,
                                              due_date=timezone.localdate() + timedelta(days=2))
            hidden = Homework.objects.create(title="Class B secret", description="For B only", academic_year=self.year,
                                             class_level=self.class_one, stream=self.stream_b, subject=self.subject,
                                             due_date=timezone.localdate() + timedelta(days=2))
            draft = Homework.objects.create(title="Draft work", description="Not announced", academic_year=self.year,
                                            class_level=self.class_one, stream=self.stream_a, subject=self.subject,
                                            due_date=timezone.localdate() + timedelta(days=2), status="draft")
            visible.attachment = ContentFile(b"parent homework test", name="homework.txt")
            visible.save(update_fields=["attachment"])
            event = SchoolCalendarEvent.objects.create(title="Exam day", start_date=timezone.localdate() + timedelta(days=3),
                                                        end_date=timezone.localdate() + timedelta(days=3),
                                                        class_level=self.class_one, is_published=True)
            SchoolCalendarEvent.objects.create(title="Draft event", start_date=timezone.localdate() + timedelta(days=3),
                                                end_date=timezone.localdate() + timedelta(days=3), is_published=False)
        self.client.force_login(self.parent_user)
        listing = self.client.get(reverse("parent_homework"))
        self.assertContains(listing, "Class A work")
        self.assertNotContains(listing, "Class B secret")
        self.assertNotContains(listing, "Draft work")
        self.assertEqual(self.client.get(reverse("parent_homework_download", args=[visible.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("parent_homework_download", args=[hidden.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("parent_homework_download", args=[draft.pk])).status_code, 404)
        calendar = self.client.get(reverse("parent_calendar"))
        self.assertContains(calendar, "Exam day")
        self.assertNotContains(calendar, "Draft event")
        self.client.force_login(self.outsider)
        self.assertNotContains(self.client.get(reverse("parent_calendar")), "Exam day")
        self.assertNotContains(self.client.get(reverse("parent_homework")), "Class A work")

    def test_homework_never_combines_different_child_class_and_stream(self):
        with school_context(self.school.pk):
            second_class_stream = Stream.objects.create(class_level=self.class_two, name="C")
            Student.objects.create(
                admission_number="LA003", first_name="Younger", last_name="Child",
                gender="male", parent_guardian=self.parent, class_level=self.class_two,
                stream=second_class_stream,
            )
            Homework.objects.create(
                title="Wrong combined class and stream", description="Not for these children",
                academic_year=self.year, class_level=self.class_one, stream=second_class_stream,
                subject=self.subject, due_date=timezone.localdate() + timedelta(days=1),
            )
            Homework.objects.create(
                title="Second child's real work", description="For Form Two C",
                academic_year=self.year, class_level=self.class_two, stream=second_class_stream,
                subject=self.subject, due_date=timezone.localdate() + timedelta(days=1),
            )
        self.client.force_login(self.parent_user)
        listing = self.client.get(reverse("parent_homework"))
        self.assertContains(listing, "Form Two C")
        self.assertNotContains(listing, "Wrong combined class and stream")

    def test_report_card_requires_published_exam_for_own_child(self):
        self.client.force_login(self.parent_user)
        url = reverse("parent_report_card_pdf", args=[self.child.pk, self.exam.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        with school_context(self.school.pk):
            self.exam.status = "published"
            self.exam.save(update_fields=["status"])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn("attachment", response["Content-Disposition"])
        if os.environ.get("SCHOOLLINK_PHASE9_PDF_PREVIEW"):
            Path(os.environ["SCHOOLLINK_PHASE9_PDF_PREVIEW"]).write_bytes(response.content)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(reverse("parent_report_card_pdf", args=[self.other_child.pk, self.exam.pk])).status_code, 404)

    def test_read_status_is_school_bound_and_post_only(self):
        with school_context(self.school.pk):
            SchoolCalendarEvent.objects.create(title="New calendar", start_date=timezone.localdate() + timedelta(days=2),
                                               end_date=timezone.localdate() + timedelta(days=2), is_published=True)
        self.client.force_login(self.parent_user)
        self.assertContains(self.client.get(reverse("parent_notifications")), "New calendar")
        self.assertEqual(ParentNotificationRead.all_objects.count(), 0)
        self.assertEqual(self.client.get(reverse("parent_notifications_mark_read")).status_code, 405)
        self.assertEqual(self.client.post(reverse("parent_notifications_mark_read")).status_code, 302)
        self.assertEqual(ParentNotificationRead.all_objects.filter(parent=self.parent).count(), 1)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("parent_notifications")).status_code, 200)
        self.assertEqual(ParentNotificationRead.all_objects.filter(parent=self.other_parent).count(), 0)
