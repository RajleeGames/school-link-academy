"""Phase 16: searchable, paginated school queues stay tenant-scoped."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from academics.models import ClassLevel
from accounts.models import (ParentConversation, ParentLeaveRequest, ParentMessage,
                             ParentProfileChangeRequest, SchoolMembership)
from schools.models import SchoolProfile
from schools.tenancy import school_context
from students.models import ParentGuardian, Student


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class StaffQueueTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="Test Academy")
        self.other = SchoolProfile.objects.create(name="Private Academy")
        self.staff = User.objects.create_user("queue_staff", password="test-password")
        self.parent_user = User.objects.create_user("queue_parent", password="test-password")
        SchoolMembership.objects.create(school=self.school, user=self.staff, role="admin")
        SchoolMembership.objects.create(school=self.school, user=self.parent_user, role="parent")
        with school_context(self.school.pk):
            form_one = ClassLevel.objects.create(name="Form One")
            self.parent = ParentGuardian.objects.create(user=self.parent_user, full_name="Rashida Ally", phone="0712345000")
            self.student = Student.objects.create(
                admission_number="QUE001", first_name="Imani", last_name="Ally",
                gender="female", class_level=form_one, parent_guardian=self.parent,
            )
        self.client.force_login(self.staff)

    def test_inbox_search_filters_and_pagination_beyond_100(self):
        with school_context(self.school.pk):
            for index in range(106):
                thread = ParentConversation.objects.create(parent=self.parent, subject=f"Family question {index:03d}")
                ParentMessage.objects.create(conversation=thread, sender=self.parent_user,
                                             sender_role="parent", body=f"Question body {index:03d}")
            ParentMessage.objects.create(conversation=thread, sender=self.staff,
                                         sender_role="staff", body="School replied")
            thread.save(update_fields=["updated_at"])
        with school_context(self.other.pk):
            outsider = ParentGuardian.objects.create(full_name="Other family", phone="0700000000")
            private = ParentConversation.objects.create(parent=outsider, subject="Private outside school")
        inbox = self.client.get(reverse("staff_parent_inbox"))
        self.assertEqual(inbox.status_code, 200)
        self.assertEqual(inbox.context["inbox_total"], 106)
        self.assertEqual(inbox.context["inbox_needs_reply"], 105)
        self.assertEqual(len(inbox.context["conversations"]), 20)
        self.assertNotContains(inbox, "Private outside school")
        page_six = self.client.get(reverse("staff_parent_inbox") + "?page=6")
        self.assertEqual(len(page_six.context["conversations"]), 6)
        unanswered = self.client.get(reverse("staff_parent_inbox") + "?status=needs_reply&q=Family+question+105")
        self.assertEqual(unanswered.context["conversations"].paginator.count, 0)
        searched = self.client.get(reverse("staff_parent_inbox") + "?q=Family+question+105")
        self.assertEqual(searched.context["conversations"].paginator.count, 1)
        self.assertEqual(self.client.get(reverse("staff_parent_thread", args=[private.pk])).status_code, 404)

    def test_requests_filter_paginate_and_review_returns_to_queue(self):
        with school_context(self.school.pk):
            for index in range(32):
                ParentProfileChangeRequest.objects.create(
                    parent=self.parent, phone=f"07123{index:05d}", email=f"parent{index}@example.test",
                )
            for index in range(20):
                ParentLeaveRequest.objects.create(
                    parent=self.parent, student=self.student,
                    start_date=timezone.localdate() + timedelta(days=1),
                    end_date=timezone.localdate() + timedelta(days=2), reason=f"Leave reason {index}",
                )
        url = reverse("staff_parent_requests")
        initial = self.client.get(url)
        self.assertEqual(initial.context["requests_total"], 52)
        self.assertEqual(initial.context["requests_pending"], 52)
        self.assertEqual(len(initial.context["page_obj"]), 15)
        page_three = self.client.get(url + "?type=profile&page=3")
        self.assertEqual(len(page_three.context["page_obj"]), 2)
        leaves = self.client.get(url + "?type=leave&q=reason+19")
        self.assertEqual(leaves.context["page_obj"].paginator.count, 1)
        profile = ParentProfileChangeRequest.all_objects.filter(school=self.school).first()
        back = url + "?type=profile&status=pending&page=2"
        reviewed = self.client.post(reverse("staff_review_profile_request", args=[profile.pk]), {
            "decision": "rejected", "review_note": "Please contact the school", "next": back,
        })
        self.assertRedirects(reviewed, back)
        profile.refresh_from_db()
        self.assertEqual(profile.status, "rejected")
        self.assertEqual(profile.review_note, "Please contact the school")
        other = self.client.post(reverse("staff_review_profile_request", args=[profile.pk]), {
            "decision": "approved", "next": "https://untrusted.example/",
        })
        self.assertEqual(other.status_code, 404)  # reviewed requests cannot be reviewed twice

    def test_default_combines_both_types_prioritizes_pending_and_exposes_class(self):
        with school_context(self.school.pk):
            past = ParentProfileChangeRequest.objects.create(
                parent=self.parent, phone="0712300000", status="approved", review_note="Verified",
            )
            ParentLeaveRequest.objects.create(
                parent=self.parent, student=self.student, start_date=timezone.localdate(),
                end_date=timezone.localdate() + timedelta(days=2), reason="School trip",
            )
            recent = ParentProfileChangeRequest.objects.create(
                parent=self.parent, phone="0712399999", status="pending",
            )
            ParentProfileChangeRequest.objects.filter(pk=past.pk).update(
                submitted_at=timezone.now() + timedelta(days=1),
            )
        url = reverse("staff_parent_requests")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["kind"], "all")
        self.assertEqual(response.context["status"], "all")
        self.assertEqual(response.context["page_obj"].paginator.count, 3)
        entries = response.context["entries"]
        self.assertEqual([entry["record"].status for entry in entries], ["pending", "pending", "approved"])
        self.assertEqual({entry["kind"] for entry in entries}, {"profile", "leave"})
        self.assertEqual(entries[0]["record"].pk, recent.pk)
        self.assertContains(response, "Form One")
        self.assertContains(response, "QUE001")
        self.assertContains(response, "Linked students")
        by_class = self.client.get(url + "?q=Form+One")
        self.assertEqual(by_class.context["page_obj"].paginator.count, 3)
        history = self.client.get(url + "?status=reviewed")
        self.assertEqual(history.context["page_obj"].paginator.count, 1)
        self.assertEqual(history.context["entries"][0]["record"].pk, past.pk)
        self.assertContains(history, "Verified")
        self.assertNotContains(history, "School trip")

    def test_staff_thread_preserves_safe_search_return_link(self):
        with school_context(self.school.pk):
            conversation = ParentConversation.objects.create(parent=self.parent, subject="Fee follow-up")
            ParentMessage.objects.create(conversation=conversation, sender=self.parent_user,
                                         sender_role="parent", body="Is the receipt ready?")
        url = reverse("staff_parent_thread", args=[conversation.pk])
        back = reverse("staff_parent_inbox") + "?status=needs_reply&q=Fee"
        page = self.client.get(url, {"back": back})
        self.assertContains(page, "Back to inbox")
        self.assertEqual(page.context["thread_back"], back)
        malicious = self.client.get(url, {"back": "https://untrusted.example/"})
        self.assertEqual(malicious.context["thread_back"], reverse("staff_parent_inbox"))
        response = self.client.post(url, {"body": "Yes, ready for collection.", "back": back})
        self.assertEqual(response.status_code, 302)
        self.assertIn("back=", response.url)
        self.assertEqual(ParentMessage.all_objects.filter(conversation=conversation).count(), 2)
