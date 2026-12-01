"""Phase 19: preserve username logins and verify phone/email aliases safely."""

import re
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .identity import normalize_phone, request_contact_code, verify_contact_code
from .models import ContactVerificationChallenge, VerifiedLoginContact
from .models import SchoolMembership
from communications.models import SchoolSMSConfiguration, SchoolSMSDispatchLog
from schools.models import SchoolProfile


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="School Link <support@example.com>",
    SCHOOLLINK_PLATFORM_EMAIL_ENABLED=True,
)
class ContactIdentityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("oldschooluser", password="Secure-Test-1234")

    def test_phone_formats_are_canonical(self):
        self.assertEqual(normalize_phone("0712 345 678"), "255712345678")
        self.assertEqual(normalize_phone("+255712345678"), "255712345678")
        self.assertEqual(normalize_phone("255712345678"), "255712345678")
        self.assertIsNone(normalize_phone("123"))

    def test_verified_email_logs_in_without_changing_old_username(self):
        with self.assertRaises(ValidationError):
            request_contact_code(user=self.user, kind="email", value="owner@school.example", password="wrong")
        request_contact_code(user=self.user, kind="email", value="Owner@School.Example",
                             password="Secure-Test-1234")
        match = re.search(r"\b\d{6}\b", mail.outbox[-1].body)
        self.assertIsNotNone(match)
        self.assertEqual(verify_contact_code(user=self.user, kind="email", code="000000"), None)
        self.assertEqual(ContactVerificationChallenge.objects.get(user=self.user).attempts, 1)
        self.assertEqual(verify_contact_code(user=self.user, kind="email", code=match.group()),
                         "owner@school.example")
        self.assertTrue(VerifiedLoginContact.objects.filter(value="owner@school.example").exists())
        response = self.client.post(reverse("login"), {
            "username": "owner@school.example", "password": "Secure-Test-1234",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)
        self.client.logout()
        response = self.client.post(reverse("login"), {
            "username": "oldschooluser", "password": "Secure-Test-1234",
        })
        self.assertEqual(response.status_code, 302)

    def test_phone_requires_enabled_provider_and_ownership(self):
        with self.assertRaises(ValidationError):
            request_contact_code(user=self.user, kind="phone", value="0712345678",
                                 password="Secure-Test-1234")
        with override_settings(SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED=True,
                               SCHOOLLINK_SMS_LIVE_ENABLED=True,
                               SCHOOLLINK_SHARED_SMS_SENDER_MODE=True,
                               SCHOOLLINK_DEFAULT_SMS_SENDER="WORLDLINK",
                               SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED=True,
                               SCHOOLLINK_BEEM_API_KEY="fake", SCHOOLLINK_BEEM_SECRET_KEY="fake"):
            school = SchoolProfile.objects.create(name="SMS Test School")
            SchoolMembership.objects.update_or_create(
                school=school, user=self.user, defaults={"role": "admin", "is_active": True},
            )
            config = SchoolSMSConfiguration.objects.create(
                school=school, requested_sender="WORLDLINK", approved_sender="WORLDLINK",
                is_sender_approved=True, sending_enabled=True, available_credits=1,
            )
            with patch("communications.services.BeemSMSProvider.send", return_value="test") as send:
                number = request_contact_code(user=self.user, kind="phone", value="0712345678",
                                              password="Secure-Test-1234")
                self.assertEqual(number, "255712345678")
                send.assert_called_once()
                config.refresh_from_db()
                self.assertEqual(config.available_credits, 0)
                self.assertEqual(SchoolSMSDispatchLog.objects.get().kind, "account_security")
            ContactVerificationChallenge.objects.filter(user=self.user, kind="phone").update(
                created_at=timezone.now() - timedelta(minutes=2),
            )
            with patch("communications.services.BeemSMSProvider.send") as send:
                with self.assertRaises(ValidationError):
                    request_contact_code(user=self.user, kind="phone", value="0712222222",
                                         password="Secure-Test-1234")
                send.assert_not_called()

    def test_unverified_contact_is_not_login_identity(self):
        self.user.email = "unverified@school.example"
        self.user.save(update_fields=["email"])
        self.assertEqual(self.client.post(reverse("login"), {
            "username": "unverified@school.example", "password": "Secure-Test-1234",
        }).status_code, 200)

    @override_settings(SCHOOLLINK_PLATFORM_EMAIL_ENABLED=False)
    def test_email_codes_cannot_be_sent_until_platform_email_is_enabled(self):
        with self.assertRaises(ValidationError):
            request_contact_code(user=self.user, kind="email", value="owner@school.example",
                                 password="Secure-Test-1234")

    def test_security_page_requires_login(self):
        self.assertEqual(self.client.get(reverse("account_security")).status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("account_security")).status_code, 200)

    def test_security_page_can_verify_email_without_school_context(self):
        self.client.force_login(self.user)
        path = reverse("account_security")
        response = self.client.post(path, {
            "action": "request", "kind": "email", "destination": "contact@school.example",
            "password": "Secure-Test-1234",
        })
        self.assertRedirects(response, path)
        code = re.search(r"\b\d{6}\b", mail.outbox[-1].body).group()
        self.assertRedirects(self.client.post(path, {
            "action": "verify", "kind": "email", "code": code,
        }), path)
        self.assertContains(self.client.get(path), "contact@school.example")

