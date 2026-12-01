"""Phase 18: signed website intake and one-use administrator invitations."""

import hashlib
import hmac
import json
import time

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import SchoolMembership
from schools.models import SchoolApplication, SchoolProfile


@override_settings(
    SCHOOLLINK_MULTI_SCHOOL_ENABLED=True,
    SCHOOLLINK_PUBLIC_SCHOOL_APPLICATIONS_ENABLED=True,
    SCHOOLLINK_WEBSITE_INTAKE_SECRET="test-internal-long-secret-do-not-deploy",
)
class WebsiteOnboardingTests(TestCase):
    def setUp(self):
        self.path = reverse("website_school_application")
        self.payload = {
            "school_name": "Moshi Academy", "short_name": "MA", "school_type": "primary",
            "school_mode": "day", "school_email": "school@moshi.example",
            "contact_name": "School Director", "contact_email": "owner@moshi.example",
            "contact_phone": "0712345678", "requested_username": "moshi_admin",
            "region": "Kilimanjaro", "district": "Moshi", "estimated_students": 300,
            "registration_number": "T-123", "applicant_role": "Headteacher", "preferred_plan": "starter",
        }

    def signed_post(self, payload=None, *, signature=None, stamp=None):
        body = json.dumps(payload if payload is not None else self.payload, separators=(",", ":")).encode()
        stamp = str(stamp if stamp is not None else int(time.time()))
        sig = signature if signature is not None else hmac.new(
            b"test-internal-long-secret-do-not-deploy", stamp.encode() + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        return self.client.post(
            self.path, data=body, content_type="application/json",
            HTTP_X_SCHOOLLINK_TIMESTAMP=stamp, HTTP_X_SCHOOLLINK_SIGNATURE=sig,
        )

    def test_unsigned_and_stale_requests_are_rejected_without_mutation(self):
        self.assertEqual(self.client.post(self.path, {}, content_type="application/json").status_code, 403)
        self.assertEqual(self.signed_post(signature="bad").status_code, 403)
        self.assertEqual(self.signed_post(stamp=int(time.time()) - 1000).status_code, 403)
        self.assertFalse(SchoolApplication.objects.exists())

    def test_valid_request_enters_worldlink_queue_but_creates_no_school_or_login(self):
        response = self.signed_post()
        self.assertEqual(response.status_code, 201)
        application = SchoolApplication.objects.get()
        self.assertEqual(application.status, "pending")
        self.assertEqual(application.region, "Kilimanjaro")
        self.assertEqual(application.preferred_plan, "starter")
        self.assertFalse(SchoolProfile.objects.exists())
        self.assertFalse(User.objects.exists())
        self.assertEqual(self.signed_post().status_code, 422)
        self.assertEqual(SchoolApplication.objects.count(), 1)

    def test_incomplete_or_bad_payload_is_not_saved(self):
        self.assertEqual(self.signed_post({"school_name": "Bad"}).status_code, 422)
        self.assertEqual(self.signed_post({**self.payload, "preferred_plan": "invalid"}).status_code, 422)
        self.assertFalse(SchoolApplication.objects.exists())

    @override_settings(SCHOOLLINK_PUBLIC_SCHOOL_APPLICATIONS_ENABLED=False)
    def test_api_is_closed_by_default(self):
        self.assertEqual(self.signed_post().status_code, 503)

    def test_only_worldlink_can_approve_and_invite_and_token_is_one_use(self):
        self.assertEqual(self.signed_post().status_code, 201)
        application = SchoolApplication.objects.get()
        review = reverse("platform_application_review", args=[application.pk])
        self.assertIn(self.client.get(review).status_code, (302, 403))
        ordinary = User.objects.create_user("ordinary", password="Ordinary-Password-123")
        self.client.force_login(ordinary)
        self.assertEqual(self.client.post(review, {"action": "approve_invite"}).status_code, 403)
        self.client.logout()

        platform = User.objects.create_superuser("wl_owner", "wl@example.com", "Test-Owner-Password-123")
        self.client.force_login(platform)
        response = self.client.post(review, {"action": "approve_invite", "trial_days": 14}, follow=True)
        self.assertEqual(response.status_code, 200)
        application.refresh_from_db()
        self.assertEqual(application.status, "approved")
        school = application.linked_school
        self.assertEqual(school.address, "Moshi, Kilimanjaro")
        self.assertEqual(school.registration_number, "T-123")
        administrator = User.objects.get(username="moshi_admin")
        self.assertFalse(administrator.has_usable_password())
        self.assertEqual(SchoolMembership.objects.get(user=administrator, school=school).role, "admin")
        self.assertTrue(administrator.account_profile.must_change_password)
        invite = response.context["invite_url"]
        self.assertIn("/school-invite/", invite)
        self.assertEqual(self.client.post(review, {"action": "approve_invite"}).status_code, 200)
        self.assertEqual(SchoolProfile.objects.count(), 1)

        self.client.logout()
        accept = self.client.get(invite, follow=True)
        self.assertEqual(accept.status_code, 200)
        self.assertContains(accept, "Set up your school login")
        final_path = accept.request["PATH_INFO"]
        self.assertEqual(self.client.post(final_path, {
            "new_password1": "New-Secure-Admin-Password-123",
            "new_password2": "New-Secure-Admin-Password-123",
        }).status_code, 302)
        administrator.refresh_from_db()
        self.assertTrue(administrator.check_password("New-Secure-Admin-Password-123"))
        self.assertFalse(administrator.account_profile.must_change_password)
        self.assertContains(self.client.get(invite, follow=True), "invalid or has expired")
