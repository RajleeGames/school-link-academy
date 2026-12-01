"""Parent data isolation, publishing gates and zero-SMS preview checks."""

import tempfile
from datetime import date

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from academics.models import AcademicYear, ClassLevel, Subject
from accounts.models import ParentPortalDocument, ParentPortalNotice, SchoolMembership
from communications.automation import get_school_rules, plan_automation, queue_automation
from communications.models import ParentSMSConsent, SMSAutomationRule, SMSCampaign
from exams.models import Exam, ExamResult, ExamType
from fees.models import StudentInvoice
from schools.models import SchoolProfile
from schools.tenancy import school_context
from students.models import ParentGuardian, Student


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class ParentExperienceTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        media_override = override_settings(MEDIA_ROOT=self.media.name)
        media_override.enable()
        self.addCleanup(media_override.disable)

        self.a = SchoolProfile.objects.create(name="Sunrise Academy")
        self.b = SchoolProfile.objects.create(name="River School")
        self.parent_user = User.objects.create_user("sunrise_parent", password="Safe-Parent-Password-001")
        self.staff_user = User.objects.create_user("sunrise_admin", password="Safe-Admin-Password-001")
        self.other_user = User.objects.create_user("river_parent", password="Safe-Other-Password-001")
        for school, user, role in ((self.a, self.parent_user, "parent"),
                                   (self.a, self.staff_user, "admin"),
                                   (self.b, self.other_user, "parent")):
            SchoolMembership.objects.update_or_create(
                school=school, user=user, defaults={"role": role, "is_active": True},
            )
        with school_context(self.a.pk):
            self.class_a = ClassLevel.objects.create(name="Form One")
            self.parent_a = ParentGuardian.objects.create(
                user=self.parent_user, full_name="Kato Parent", phone="0712345678",
            )
            self.student_a = Student.objects.create(
                admission_number="A-001", first_name="Kato", last_name="Child",
                gender="male", class_level=self.class_a, parent_guardian=self.parent_a,
            )
            self.year_a = AcademicYear.objects.create(
                name="2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            )
            self.invoice_a = StudentInvoice.objects.create(
                student=self.student_a, academic_year=self.year_a, invoice_number="INV-A1",
                total_amount=50000, due_date=timezone.localdate(),
            )
            self.type_a = ExamType.objects.create(name="End Term")
            self.subject_a = Subject.objects.create(name="Mathematics", code="MATH")
            self.exam_a = Exam.objects.create(
                name="Term Examination", exam_type=self.type_a,
                academic_year=self.year_a, class_level=self.class_a, status="draft",
            )
            self.result_a = ExamResult.objects.create(
                exam=self.exam_a, student=self.student_a, subject=self.subject_a, marks=92,
            )
        with school_context(self.b.pk):
            self.class_b = ClassLevel.objects.create(name="Form One")
            self.parent_b = ParentGuardian.objects.create(
                user=self.other_user, full_name="River Parent", phone="0712345679",
            )
            self.student_b = Student.objects.create(
                admission_number="B-001", first_name="River", last_name="Child",
                gender="female", class_level=self.class_b, parent_guardian=self.parent_b,
            )

    def test_parent_dashboard_and_notifications_use_only_own_school(self):
        self.client.force_login(self.parent_user)
        response = self.client.get(reverse("parent_portal_home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kato Child")
        self.assertContains(response, "50,000")
        self.assertNotContains(response, "River Child")
        self.assertEqual(self.client.get(reverse("parent_notifications")).status_code, 200)
        self.assertEqual(self.client.get(reverse("parent_documents")).status_code, 200)
        self.assertEqual(self.client.get(reverse("parent_student_invoices", args=[self.student_b.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("parent_student_results", args=[self.student_b.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("parent_student_payments", args=[self.student_b.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("parent_student_attendance", args=[self.student_b.pk])).status_code, 404)

    def test_parent_dashboard_identifies_signed_in_guardian_and_student_class(self):
        with school_context(self.a.pk):
            self.parent_a.relationship = "mother"
            self.parent_a.email = "kato-parent@example.test"
            self.parent_a.save(update_fields=["relationship", "email"])
        self.client.force_login(self.parent_user)
        dashboard = self.client.get(reverse("parent_portal_home"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "Signed in as parent / guardian")
        self.assertContains(dashboard, "Kato Parent")
        self.assertContains(dashboard, "Mother")
        self.assertContains(dashboard, "Sunrise Academy")
        self.assertContains(dashboard, "kato-parent@example.test")
        self.assertContains(dashboard, "Form One")
        self.assertContains(dashboard, "A-001")
        self.assertContains(dashboard, 'href="/parent-portal/profile/"')
        self.assertNotContains(dashboard, "River Parent")
        self.client.force_login(self.other_user)
        other_dashboard = self.client.get(reverse("parent_portal_home"))
        self.assertContains(other_dashboard, "River Parent")
        self.assertNotContains(other_dashboard, "Kato Parent")
        self.assertNotContains(other_dashboard, "kato-parent@example.test")

    def test_parent_cannot_see_unpublished_exam_marks(self):
        self.client.force_login(self.parent_user)
        path = reverse("parent_student_results", args=[self.student_a.pk])
        response = self.client.get(path)
        self.assertNotContains(response, "Term Examination")
        self.assertNotRegex(response.content.decode(), r'class="sl-result-mark"[^>]*>\s*92(?:\.0+)?\s*</span>')
        with school_context(self.a.pk):
            self.exam_a.status = "published"
            self.exam_a.save(update_fields=["status"])
        response = self.client.get(path)
        self.assertContains(response, "Term Examination")
        self.assertRegex(response.content.decode(), r'class="sl-result-mark"[^>]*>\s*92(?:\.0+)?\s*</span>')
        invalid_response = self.client.get(path + "?exam=not-a-number")
        self.assertNotRegex(invalid_response.content.decode(), r'class="sl-result-mark"[^>]*>\s*92(?:\.0+)?\s*</span>')
        self.exam_a.refresh_from_db()
        self.assertIsNotNone(self.exam_a.published_at)

    def test_parent_notices_and_files_enforce_publishing_and_audience(self):
        with school_context(self.a.pk):
            global_notice = ParentPortalNotice.objects.create(
                title="Sunrise Circular", body="Open day is Friday", is_published=True,
            )
            ParentPortalNotice.objects.create(title="Staff draft", body="Secret", is_published=False)
            ParentPortalNotice.objects.create(
                title="Child homework letter", body="Personal", student=self.student_a, is_published=True,
            )
            own_doc = ParentPortalDocument.objects.create(
                title="Sunrise PDF", student=self.student_a, is_published=True,
                document=ContentFile(b"%PDF-1.4\nPrivate test file", name="letter.pdf"),
            )
            draft_doc = ParentPortalDocument.objects.create(
                title="Unpublished PDF", is_published=False,
                document=ContentFile(b"%PDF-1.4\nDraft", name="draft.pdf"),
            )
        with school_context(self.b.pk):
            other_doc = ParentPortalDocument.objects.create(
                title="River PDF", is_published=True,
                document=ContentFile(b"%PDF-1.4\nRiver", name="river.pdf"),
            )
            ParentPortalNotice.objects.create(title="River notice", body="Private", is_published=True)
        self.client.force_login(self.parent_user)
        notices = self.client.get(reverse("parent_notifications"))
        self.assertContains(notices, global_notice.title)
        self.assertContains(notices, "Child homework letter")
        self.assertNotContains(notices, "Staff draft")
        self.assertNotContains(notices, "River notice")
        docs = self.client.get(reverse("parent_documents"))
        self.assertContains(docs, "Sunrise PDF")
        self.assertNotContains(docs, "Unpublished PDF")
        self.assertNotContains(docs, "River PDF")
        good = self.client.get(reverse("parent_document_download", args=[own_doc.pk]))
        try:
            self.assertEqual(good.status_code, 200)
            self.assertIn("attachment", good["Content-Disposition"])
            self.assertIn(b"Private test file", b"".join(good.streaming_content))
        finally:
            good.close()
        self.assertEqual(self.client.get(reverse("parent_document_download", args=[draft_doc.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("parent_document_download", args=[other_doc.pk])).status_code, 404)
        self.client.force_login(self.staff_user)
        response = self.client.post(reverse("parent_document_edit", args=[own_doc.pk]), {
            "title": "Sunrise PDF", "description": "Retracted",
            "category": "letter", "student": self.student_a.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.client.force_login(self.parent_user)
        self.assertEqual(self.client.get(reverse("parent_document_download", args=[own_doc.pk])).status_code, 404)

    def test_parent_cannot_publish_staff_materials_and_form_rejects_cross_school_student(self):
        self.client.force_login(self.parent_user)
        for url in (reverse("parent_materials_manage"), reverse("parent_notice_create"),
                    reverse("parent_document_create")):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.staff_user)
        response = self.client.post(reverse("parent_notice_create"), {
            "title": "Wrong class", "body": "Do not publish", "student": self.student_b.pk,
            "is_published": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ParentPortalNotice.objects.filter(title="Wrong class").exists())
        good = self.client.post(reverse("parent_notice_create"), {
            "title": "Weekly timetable", "body": "Posted for parents", "is_published": "on",
        })
        self.assertEqual(good.status_code, 302)
        self.assertTrue(ParentPortalNotice.objects.filter(school=self.a, title="Weekly timetable").exists())

    @override_settings(DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_published_result_sms_is_opt_in_consent_checked_and_idempotent(self):
        rule = next(rule for rule in get_school_rules(self.a) if rule.event_key == SMSAutomationRule.RESULT_PUBLISHED)
        today = timezone.localdate()
        self.assertFalse(rule.is_enabled)
        self.assertEqual(plan_automation(self.a, rule, today)["eligible"], 0)
        with school_context(self.a.pk):
            self.exam_a.status = "published"
            self.exam_a.save(update_fields=["status"])
        self.assertEqual(plan_automation(self.a, rule, today)["eligible"], 0)
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Written")
            rule.is_enabled = True
            rule.save(update_fields=["is_enabled"])
        planned = plan_automation(self.a, rule, today)
        self.assertEqual(planned["eligible"], 1)
        self.assertIn("Term Examination", planned["recipients"][0]["body"])
        self.assertNotIn("92", planned["recipients"][0]["body"])
        self.assertEqual(queue_automation(self.a, rule, today, created_by=self.staff_user)["eligible"], 1)
        self.assertEqual(SMSCampaign.all_objects.filter(school=self.a, automation_rule=rule).count(), 1)
        self.assertEqual(plan_automation(self.a, rule, today)["eligible"], 0)
        self.assertEqual(queue_automation(self.a, rule, today)["eligible"], 0)
