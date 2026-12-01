"""Phase 20: a parent, not school staff, verifies and activates phone sign-in."""

import re
from unittest.mock import patch
from urllib.error import HTTPError

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from communications.models import SchoolSMSConfiguration, SchoolSMSCreditMovement, SchoolSMSDispatchLog
from schools.models import SchoolProfile
from students.models import ParentGuardian
from .models import (ContactVerificationChallenge, SchoolMembership,
                     VerifiedLoginContact)


@override_settings(
    SCHOOLLINK_MULTI_SCHOOL_ENABLED=True,
    SCHOOLLINK_PARENT_PHONE_ACTIVATION_ENABLED=True,
    SCHOOLLINK_SHARED_SMS_SENDER_MODE=True,
    SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED=True,
    SCHOOLLINK_SMS_LIVE_ENABLED=True,
    SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED=True,
    SCHOOLLINK_DEFAULT_SMS_SENDER="WORLDLINK",
    SCHOOLLINK_BEEM_API_KEY="unit-test-key",
    SCHOOLLINK_BEEM_SECRET_KEY="unit-test-secret",
)
class ParentActivationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.school = SchoolProfile.objects.create(name="Mudio Primary")
        self.other_school = SchoolProfile.objects.create(name="Other School")
        SchoolSMSConfiguration.objects.create(
            school=self.school, requested_sender="WORLDLINK", approved_sender="WORLDLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=20,
        )
        self.admin = User.objects.create_user("mudio_admin", password="Safe-Test-Password1234")
        self.other_admin = User.objects.create_user("other_admin", password="Safe-Test-Password1234")
        SchoolMembership.objects.create(user=self.admin, school=self.school, role="admin")
        SchoolMembership.objects.create(user=self.other_admin, school=self.other_school, role="admin")
        self.guardian = ParentGuardian.objects.create(
            school=self.school, full_name="Asha Parent", phone="0712 345 678",
        )

    def prepare(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("create_parent_login", args=[self.guardian.pk]), {
            "confirm_phone": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.guardian.refresh_from_db()
        user = self.guardian.user
        self.assertIsNotNone(user)
        self.assertFalse(user.has_usable_password())
        self.assertFalse(VerifiedLoginContact.objects.filter(user=user).exists())
        self.client.logout()
        return user

    def request_code(self):
        with patch("communications.services.BeemSMSProvider.send", return_value="mocked") as sender:
            response = self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712 345 678",
            })
        self.assertEqual(response.status_code, 302)
        sender.assert_called_once()
        sms = sender.call_args.kwargs
        self.assertEqual(sms["phone"], "255712345678")
        self.assertEqual(sms["sender"], "WORLDLINK")
        code = re.search(r"\b\d{6}\b", sms["body"]).group()
        return code

    def test_staff_creates_pending_phone_account_without_setting_password(self):
        user = self.prepare()
        self.assertEqual(user.account_profile.phone, "+255712345678")
        self.assertTrue(SchoolMembership.objects.filter(
            school=self.school, user=user, role="parent", is_active=True,
        ).exists())
        self.assertEqual(self.client.post(reverse("login"), {
            "username": "+255712345678", "password": "anything",
        }).status_code, 200)
        self.assertFalse(VerifiedLoginContact.objects.filter(user=user).exists())

    def test_phone_otp_activates_account_and_login_without_username(self):
        user = self.prepare()
        self.assertEqual(self.client.get(reverse("parent_phone_activation")).status_code, 200)
        code = self.request_code()
        url = reverse("parent_phone_activation")
        invalid = self.client.post(url, {
            "action": "verify", "phone": "0712345678", "code": "999999" if code != "999999" else "888888",
            "new_password": "Parent-Strong-Password123!", "confirm_password": "Parent-Strong-Password123!",
        })
        self.assertEqual(invalid.status_code, 302)
        self.assertEqual(ContactVerificationChallenge.objects.get(user=user).attempts, 1)
        self.assertFalse(user.has_usable_password())
        response = self.client.post(url, {
            "action": "verify", "phone": "+255712345678", "code": code,
            "new_password": "Parent-Strong-Password123!", "confirm_password": "Parent-Strong-Password123!",
        })
        self.assertRedirects(response, reverse("login"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("Parent-Strong-Password123!"))
        self.assertEqual(VerifiedLoginContact.objects.get(user=user, kind="phone").value,
                         "255712345678")
        self.assertEqual(self.client.post(reverse("login"), {
            "username": "0712345678", "password": "Parent-Strong-Password123!",
        }).status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_code_cannot_be_replayed_or_used_for_wrong_number(self):
        self.prepare()
        code = self.request_code()
        url = reverse("parent_phone_activation")
        payload = {"action": "verify", "phone": "0712345678", "code": code,
                   "new_password": "Parent-Strong-Password123!", "confirm_password": "Parent-Strong-Password123!"}
        self.assertEqual(self.client.post(url, {**payload, "phone": "0712999999"}).status_code, 302)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertTrue(VerifiedLoginContact.objects.filter(kind="phone", value="255712345678").exists())
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(VerifiedLoginContact.objects.filter(kind="phone", value="255712345678").count(), 1)

    def test_unknown_phone_has_identical_request_response_and_does_not_send(self):
        self.prepare()
        with patch("communications.services.BeemSMSProvider.send") as sender:
            response = self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0799111222",
            }, follow=True)
        self.assertContains(response, "If your school prepared this number")
        sender.assert_not_called()

    @override_settings(SCHOOLLINK_PARENT_PHONE_ACTIVATION_ENABLED=False)
    def test_live_sms_is_off_until_explicit_opt_in(self):
        self.prepare()
        with patch("communications.services.BeemSMSProvider.send") as sender:
            response = self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712345678",
            })
        self.assertEqual(response.status_code, 302)
        sender.assert_not_called()
        self.assertEqual(ContactVerificationChallenge.objects.count(), 0)

    def test_staff_cannot_create_duplicate_pending_phone_login(self):
        self.prepare()
        another = ParentGuardian.objects.create(
            school=self.other_school, full_name="Second Parent", phone="+255712345678",
        )
        self.client.force_login(self.other_admin)
        response = self.client.post(reverse("create_parent_login", args=[another.pk]), {
            "confirm_phone": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Another pending parent login")
        another.refresh_from_db()
        self.assertIsNone(another.user)

    def test_school_admin_cannot_create_parent_for_another_school(self):
        self.client.force_login(self.other_admin)
        self.assertEqual(self.client.post(reverse("create_parent_login", args=[self.guardian.pk]), {
            "confirm_phone": "on",
        }).status_code, 404)

    def test_sms_request_cooldown_prevents_repeat_provider_charges(self):
        self.prepare()
        with patch("communications.services.BeemSMSProvider.send", return_value="mocked") as sender:
            for _ in range(5):
                self.client.post(reverse("parent_phone_activation"), {
                    "action": "request", "phone": "0712345678",
                })
        sender.assert_called_once()

    def test_delivery_error_consumes_otp_without_exposing_it(self):
        user = self.prepare()
        with patch("communications.services.BeemSMSProvider.send", side_effect=TimeoutError("Private provider details")):
            response = self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712345678",
            }, follow=True)
        self.assertContains(response, "If your school prepared this number")
        self.assertNotContains(response, "Private provider details")
        self.assertIsNotNone(ContactVerificationChallenge.objects.get(user=user).consumed_at)

    def test_parent_activation_debits_only_its_own_school(self):
        self.prepare()
        SchoolSMSConfiguration.objects.create(
            school=self.other_school, requested_sender="WORLDLINK", approved_sender="WORLDLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=50,
        )
        self.request_code()
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.school).available_credits, 19)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.other_school).available_credits, 50)
        self.assertEqual(SchoolSMSCreditMovement.objects.get(school=self.school).amount, -1)
        log = SchoolSMSDispatchLog.objects.get(school=self.school)
        self.assertEqual(log.status, SchoolSMSDispatchLog.STATUS_SUBMITTED)
        self.assertEqual(log.estimated_credits, 1)

    def test_zero_credit_parent_activation_does_not_submit_or_debit_other_school(self):
        self.prepare()
        SchoolSMSConfiguration.objects.filter(school=self.school).update(available_credits=0)
        SchoolSMSConfiguration.objects.create(
            school=self.other_school, requested_sender="WORLDLINK", approved_sender="WORLDLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=75,
        )
        with patch("communications.billing.BeemSMSProvider.send") as sender:
            response = self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712 345 678",
            }, follow=True)
        sender.assert_not_called()
        self.assertContains(response, "If your school prepared this number")
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.school).available_credits, 0)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.other_school).available_credits, 75)
        self.assertFalse(SchoolSMSCreditMovement.objects.exists())
        log = SchoolSMSDispatchLog.objects.get()
        self.assertEqual(log.status, SchoolSMSDispatchLog.STATUS_BLOCKED)
        self.assertEqual(log.error_code, "NO_CREDITS")
        self.assertNotIn("0712345678", log.error_summary)

    def test_uncertain_sms_outcome_keeps_credit_reserved_for_manual_review(self):
        self.prepare()
        with patch("communications.billing.BeemSMSProvider.send", side_effect=TimeoutError("Provider timeout")):
            self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712 345 678",
            })
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.school).available_credits, 19)
        self.assertEqual(SchoolSMSDispatchLog.objects.get().status, SchoolSMSDispatchLog.STATUS_UNKNOWN)

    def test_definite_provider_rejection_refunds_school_and_records_audit(self):
        self.prepare()
        rejected = HTTPError("https://provider.example/send", 401, "Rejected", {}, None)
        with patch("communications.billing.BeemSMSProvider.send", side_effect=rejected):
            self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712 345 678",
            })
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.school).available_credits, 20)
        self.assertEqual(list(SchoolSMSCreditMovement.objects.filter(school=self.school).values_list(
            "amount", flat=True,
        )), [-1, 1])
        log = SchoolSMSDispatchLog.objects.get(school=self.school)
        self.assertEqual(log.status, SchoolSMSDispatchLog.STATUS_REJECTED)
        self.assertEqual(log.error_code, "HTTP_401")

    def test_school_changing_guardian_phone_invalidates_unactivated_number(self):
        self.prepare()
        self.guardian.phone = "0712333444"
        self.guardian.save(update_fields=["phone"])
        with patch("communications.services.BeemSMSProvider.send") as sender:
            self.client.post(reverse("parent_phone_activation"), {
                "action": "request", "phone": "0712345678",
            })
        sender.assert_not_called()

    def test_wrong_code_attempts_are_limited_per_challenge(self):
        user = self.prepare()
        code = self.request_code()
        invalid_code = "999999" if code != "999999" else "888888"
        for _ in range(7):
            self.client.post(reverse("parent_phone_activation"), {
                "action": "verify", "phone": "0712345678", "code": invalid_code,
                "new_password": "Parent-Strong-Password123!", "confirm_password": "Parent-Strong-Password123!",
            })
        self.assertEqual(ContactVerificationChallenge.objects.get(user=user).attempts, 5)
        self.client.post(reverse("parent_phone_activation"), {
            "action": "verify", "phone": "0712345678", "code": code,
            "new_password": "Parent-Strong-Password123!", "confirm_password": "Parent-Strong-Password123!",
        })
        user.refresh_from_db()
        self.assertFalse(user.has_usable_password())

    def test_prepare_requires_staff_confirmation_and_valid_number(self):
        self.client.force_login(self.admin)
        url = reverse("create_parent_login", args=[self.guardian.pk])
        self.assertEqual(self.client.post(url, {}).status_code, 200)
        self.guardian.refresh_from_db()
        self.assertIsNone(self.guardian.user_id)
        self.guardian.phone = "000"
        self.guardian.save(update_fields=["phone"])
        response = self.client.post(url, {"confirm_phone": "on"})
        self.assertEqual(response.status_code, 200)
        self.guardian.refresh_from_db()
        self.assertIsNone(self.guardian.user_id)
