"""WorldLink application notifications and duplicate-username onboarding."""

from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from communications.models import SchoolSMSConfiguration, SchoolSMSCreditMovement, SchoolSMSDispatchLog
from .models import PlatformNotification, SchoolApplication, SchoolProfile


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class PlatformNotificationTests(TestCase):
    def setUp(self):
        self.platform = User.objects.create_superuser("worldlink_owner", "wl@example.com", "secure-test")
        self.application = SchoolApplication.objects.create(
            school_name="MUDIO SCHOOL", short_name="MUDIO", school_type="primary",
            school_mode="day", school_email="office@mudio.example",
            contact_name="Owner", contact_email="owner@mudio.example",
            contact_phone="0712345678", requested_username="admin",
        )

    def test_approval_queues_notifications_and_resolves_duplicate_username(self):
        User.objects.create_user("admin", password="existing-school-user")
        self.client.force_login(self.platform)
        url = reverse("platform_application_review", args=[self.application.pk])
        response = self.client.post(url, {"action": "approve_invite", "trial_days": "14"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.application.refresh_from_db()
        self.assertEqual(self.application.status, "approved")
        self.assertNotEqual(self.application.linked_administrator.username, "admin")
        self.assertFalse(self.application.linked_administrator.has_usable_password())
        self.assertEqual(PlatformNotification.objects.filter(application=self.application).count(), 2)
        config = SchoolSMSConfiguration.objects.get(school=self.application.linked_school)
        self.assertEqual(config.available_credits, 0)
        self.assertFalse(config.sending_enabled)

    @override_settings(SCHOOLLINK_PLATFORM_EMAIL_ENABLED=True,
                       SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED=False,
                       SCHOOLLINK_ACADEMY_PUBLIC_BASE_URL="https://academy.example",
                       DEFAULT_FROM_EMAIL="School Link <support@example.com>")
    @patch("schools.management.commands.process_platform_notifications.BeemSMSProvider")
    def test_email_worker_sends_private_invite_but_sms_stays_off(self, sms_provider):
        self.client.force_login(self.platform)
        self.client.post(reverse("platform_application_review", args=[self.application.pk]), {
            "action": "approve_invite", "trial_days": "14",
        })
        output = StringIO()
        call_command("process_platform_notifications", stdout=output)
        self.assertIn("DRY RUN", output.getvalue())
        self.assertEqual(len(mail.outbox), 0)
        call_command("process_platform_notifications", live=True, stdout=output)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/school-invite/", mail.outbox[0].body)
        self.assertIn("Your account username", mail.outbox[0].body)
        self.assertEqual(PlatformNotification.objects.get(channel="email").status, "submitted")
        self.assertEqual(PlatformNotification.objects.get(channel="sms").status, "queued")
        sms_provider.assert_not_called()

    def test_credit_topup_is_worldlink_only_and_idempotent(self):
        self.client.force_login(self.platform)
        self.client.post(reverse("platform_application_review", args=[self.application.pk]), {
            "action": "approve_invite", "trial_days": "14",
        })
        self.application.refresh_from_db()
        school_id = self.application.linked_school_id
        path = reverse("platform_sms_update", args=[school_id])
        payload = {"action": "credits", "amount": "120", "reason": "Test grant", "reference": "a" * 32}
        self.assertEqual(self.client.post(path, payload).status_code, 302)
        self.assertEqual(self.client.post(path, payload).status_code, 302)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school_id=school_id).available_credits, 120)
        self.assertEqual(SchoolSMSCreditMovement.objects.filter(school_id=school_id).count(), 1)
        self.client.logout()
        normal = User.objects.create_user("ordinary", password="safe-password")
        self.client.force_login(normal)
        forbidden = self.client.post(path, payload)
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(SchoolSMSCreditMovement.objects.filter(school_id=school_id).count(), 1)

    def test_balance_correction_to_zero_keeps_immutable_history(self):
        school = SchoolProfile.objects.create(name="Credit Correction School")
        SchoolSMSConfiguration.objects.create(school=school, available_credits=120)
        self.client.force_login(self.platform)
        url = reverse("platform_sms_update", args=[school.pk])
        payload = {
            "action": "set_balance", "balance": "0", "reason": "Mistaken assignment",
            "reference": "a" * 32, "return_q": "Credit", "return_page": "1",
        }
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=school).available_credits, 0)
        movement = SchoolSMSCreditMovement.objects.get(school=school)
        self.assertEqual(movement.amount, -120)
        self.assertIn("Mistaken assignment", movement.reason)
        self.client.logout()
        ordinary = User.objects.create_user("ordinary-credit-correction", password="secure")
        self.client.force_login(ordinary)
        self.assertEqual(self.client.post(url, {
            "action": "set_balance", "balance": "100", "reference": "b" * 32,
            "reason": "Not allowed",
        }).status_code, 403)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=school).available_credits, 0)

    def test_platform_superuser_can_view_school_logos_but_not_private_files(self):
        school = SchoolProfile.objects.create(name="School With Logo")
        with TemporaryDirectory() as temp_media:
            with override_settings(MEDIA_ROOT=temp_media):
                school.logo.save("school-icon.png", SimpleUploadedFile(
                    "school-icon.png", b"test-png-data", content_type="image/png",
                ), save=True)
                self.client.force_login(self.platform)
                page = self.client.get(reverse("platform_sms_balances"))
                self.assertContains(page, school.logo.url)
                logo = self.client.get(reverse("school_media", kwargs={"asset_path": school.logo.name}))
                try:
                    self.assertEqual(logo.status_code, 200)
                    self.assertEqual(b"".join(logo.streaming_content), b"test-png-data")
                finally:
                    logo.close()
                self.assertEqual(self.client.get(reverse("school_media", kwargs={
                    "asset_path": "students/private-photo.png",
                })).status_code, 404)
                self.client.logout()
                ordinary = User.objects.create_user("ordinary-logo", password="secure")
                self.client.force_login(ordinary)
                # A school's own logo can be shown to its own signed-in users.
                # The test must still deny access to unrelated private files.
                self.assertEqual(self.client.get(reverse("school_media", kwargs={
                    "asset_path": "students/another-private-photo.png",
                })).status_code, 404)

    def test_credit_overview_search_includes_unconfigured_schools_without_writes(self):
        self.client.force_login(self.platform)
        school = SchoolProfile.objects.create(name="MUDIO ISLAMIC PRIMARY", short_name="MUDIO")
        SchoolProfile.objects.create(name="KIRINJIKO ISLAMIC SEMINARY", short_name="KISS")
        before = SchoolSMSConfiguration.objects.count()
        response = self.client.get(reverse("platform_sms_balances"), {"q": "mudio"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "MUDIO ISLAMIC PRIMARY")
        self.assertNotContains(response, "KIRINJIKO ISLAMIC SEMINARY")
        self.assertContains(response, 'type="search"')
        self.assertContains(response, 'class="sl-sms-school"')
        self.assertEqual(response.context["result_count"], 1)
        self.assertEqual(response.context["school_count"], 2)
        self.assertEqual(SchoolSMSConfiguration.objects.count(), before)
        self.assertFalse(SchoolSMSConfiguration.objects.filter(school=school).exists())

    def test_credit_overview_swahili_renders_translated_labels(self):
        self.client.force_login(self.platform)
        SchoolProfile.objects.create(name="MUDIO ISLAMIC PRIMARY")
        with translation.override("sw"):
            response = self.client.get(reverse("platform_sms_balances"), HTTP_ACCEPT_LANGUAGE="sw")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Salio la SMS za Shule")
        self.assertContains(response, "Ongeza")
        self.assertContains(response, "Rekebisha")
        self.assertContains(response, "Tafuta shule")
        self.assertContains(response, 'name="language" value="en"')
        self.assertContains(response, 'name="language" value="sw"')

    def test_platform_sms_totals_pagination_and_private_school_audit(self):
        first = SchoolProfile.objects.create(name="AA TEST SCHOOL")
        second = SchoolProfile.objects.create(name="AB TEST SCHOOL")
        SchoolSMSConfiguration.objects.create(
            school=first, available_credits=11, sending_enabled=False,
        )
        SchoolSMSConfiguration.objects.create(
            school=second, available_credits=23, sending_enabled=False,
        )
        SchoolSMSDispatchLog.objects.create(
            school=first, status=SchoolSMSDispatchLog.STATUS_UNKNOWN,
            kind=SchoolSMSDispatchLog.PARENT_ACTIVATION,
            phone_last4="5678", estimated_credits=1,
            error_code="UNCONFIRMED", error_summary="Provider outcome uncertain.",
        )
        for index in range(100):
            SchoolProfile.objects.create(name=f"PAGE TEST SCHOOL {index:03d}")
        self.client.force_login(self.platform)
        response = self.client.get(reverse("platform_sms_balances"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["configurations"]), 20)
        self.assertEqual(response.context["school_count"], 102)
        self.assertEqual(response.context["total_credits"], 34)
        self.assertEqual(response.context["total_issues"], 1)
        self.assertContains(response, "SCHOOL LINK SMS")
        self.assertNotContains(response, "WORLDLINK")
        detail = self.client.get(reverse("platform_sms_school_detail", args=[first.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "UNCONFIRMED")
        self.assertNotContains(detail, "255712345678")
        self.client.logout()
        ordinary = User.objects.create_user("school_staff", password="safe-password")
        self.client.force_login(ordinary)
        self.assertEqual(self.client.get(reverse("platform_sms_school_detail", args=[first.pk])).status_code, 403)
