from io import StringIO, BytesIO
from datetime import date, timedelta
from decimal import Decimal
import json
from urllib.error import HTTPError
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import call_command, CommandError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import SchoolMembership
from academics.models import AcademicYear, ClassLevel
from attendance.models import StudentAttendance
from fees.models import FeePayment, StudentInvoice
from schools.models import SchoolProfile
from schools.tenancy import school_context
from students.models import ParentGuardian, Student

from .models import (
    ParentSMSConsent, SMSAutomationEvent, SMSAutomationRule, SMSCampaign,
    SMSRecipient, SchoolSMSConfiguration, SchoolSMSCreditMovement, SMSTemplate,
)
from .services import (BeemSMSProvider, BeemSMSRejected, normalize_tanzanian_number,
                       prefix_school_sms, estimated_sms_parts,
                       plan_recipients, queue_campaign, validate_sms_body)
from .automation import get_school_rules, plan_automation, queue_automation


@override_settings(
    SCHOOLLINK_MULTI_SCHOOL_ENABLED=True,
    SCHOOLLINK_SHARED_SMS_SENDER_MODE=False,
    SCHOOLLINK_SMS_LIVE_ENABLED=False,
    SCHOOLLINK_SMS_DEVELOPMENT_MODE=False,
    SCHOOLLINK_BEEM_API_KEY="",
    SCHOOLLINK_BEEM_SECRET_KEY="",
)
class SchoolSMSIsolationTests(TestCase):
    def setUp(self):
        self.a = SchoolProfile.objects.create(name="Hillcrest Primary")
        self.b = SchoolProfile.objects.create(name="Valley Academy")
        self.user_a = User.objects.create_user("hillcrest", password="test-secret-2026")
        self.user_b = User.objects.create_user("valley", password="test-secret-2026")
        SchoolMembership.objects.create(school=self.a, user=self.user_a, role="admin", is_active=True)
        SchoolMembership.objects.create(school=self.b, user=self.user_b, role="admin", is_active=True)
        with school_context(self.a.pk):
            self.class_a = ClassLevel.objects.create(name="Form One")
            self.parent_a = ParentGuardian.objects.create(full_name="A Parent", phone="0712345678")
            self.student_a = Student.objects.create(
                admission_number="A01", first_name="A", last_name="Child", gender="male",
                class_level=self.class_a, parent_guardian=self.parent_a,
            )
        with school_context(self.b.pk):
            self.class_b = ClassLevel.objects.create(name="Form One")
            self.parent_b = ParentGuardian.objects.create(full_name="B Parent", phone="0712222222")
            self.student_b = Student.objects.create(
                admission_number="B01", first_name="B", last_name="Child", gender="female",
                class_level=self.class_b, parent_guardian=self.parent_b,
            )

    def test_number_normalization_and_template_safety(self):
        self.assertEqual(normalize_tanzanian_number("+255 712-345-678"), "255712345678")
        self.assertEqual(normalize_tanzanian_number("0712345678"), "255712345678")
        self.assertIsNone(normalize_tanzanian_number("+44 712345678"))
        with self.assertRaises(ValidationError):
            validate_sms_body("Hello {{user.password}}")

    def test_school_scope_and_consent_before_queue(self):
        with school_context(self.a.pk):
            preview = plan_recipients(school=self.a, body="Dear {{name}}, welcome to {{school}}")
            self.assertEqual(preview["eligible"], 0)
            self.assertEqual(preview["no_consent"], 1)
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form 2026")
            preview = plan_recipients(school=self.a, body="Dear {{name}}, welcome to {{school}}")
            self.assertEqual(preview["eligible"], 1)
            self.assertIn("Hillcrest Primary", preview["recipients"][0]["body"])
            self.assertNotIn("Valley Academy", preview["recipients"][0]["body"])
        with school_context(self.b.pk):
            self.assertEqual(plan_recipients(school=self.b, body="Test")["eligible"], 0)
            self.assertEqual(ParentSMSConsent.objects.count(), 0)

    def test_parent_sms_starts_with_registered_school_name_once(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="School form")
            plain = plan_recipients(school=self.a, body="Dear {{name}}, tuition is due.")
            self.assertEqual(
                plain["recipients"][0]["body"],
                "Hillcrest Primary\nDear A Parent, tuition is due.",
            )
            manual = plan_recipients(school=self.a, body="Hillcrest Primary\nClasses resume tomorrow.")
            self.assertEqual(manual["recipients"][0]["body"], "Hillcrest Primary\nClasses resume tomorrow.")
            placeholder = plan_recipients(school=self.a, body="{{school}}\nClasses resume tomorrow.")
            self.assertEqual(placeholder["recipients"][0]["body"], manual["recipients"][0]["body"])
            self.assertEqual(prefix_school_sms("Hello", self.a), "Hillcrest Primary\nHello")

    def test_school_prefix_counts_towards_sms_length_and_credit_estimate(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="School form")
            body = "a" * 145
            plan = plan_recipients(school=self.a, body=body)
            formatted = plan["recipients"][0]["body"]
            self.assertEqual(estimated_sms_parts(body), 1)
            self.assertEqual(estimated_sms_parts(formatted), 2)
            too_long = plan_recipients(school=self.a, body="z" * 480)
            self.assertEqual(too_long["eligible"], 0)
            self.assertEqual(too_long["too_long"], 1)
            self.assertEqual(too_long["invalid"], 0)

    def test_shared_parent_phone_is_deduplicated(self):
        with school_context(self.a.pk):
            Student.objects.create(
                admission_number="A02", first_name="Sibling", last_name="Child", gender="female",
                class_level=self.class_a, parent_guardian=self.parent_a,
            )
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="School form")
            plan = plan_recipients(school=self.a, body="School update")
            self.assertEqual(plan["eligible"], 1)
            self.assertEqual(plan["duplicates"], 1)

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_development_preview_includes_existing_unconsented_and_unlinked_parents(self):
        with school_context(self.a.pk):
            unlinked = ParentGuardian.objects.create(full_name="Unlinked Guardian", phone="0655123456")
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_compose"), {
            "name": "Whole directory", "body": "Hello {{name}} at {{school}}",
            "audience": "contacts", "class_level": "", "action": "preview",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["preview"]["eligible"], 2)
        self.assertEqual(response.context["preview"]["unconsented_included"], 2)
        self.assertEqual(response.context["preview"]["no_consent"], 0)
        response = self.client.post(reverse("sms_compose"), {
            "name": "Whole directory", "body": "Hello {{name}} at {{school}}",
            "audience": "contacts", "class_level": "", "action": "queue",
        })
        self.assertEqual(response.status_code, 302)
        campaign = SMSCampaign.all_objects.get()
        self.assertTrue(campaign.development_only)
        self.assertEqual(SMSRecipient.all_objects.filter(school=self.a).count(), 2)
        no_child = SMSRecipient.all_objects.get(parent=unlinked)
        self.assertIsNone(no_child.student_id)
        self.assertIn("Unlinked Guardian", no_child.body)
        self.assertNotIn("Valley Academy", no_child.body)

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_development_preview_cannot_include_other_school_contacts(self):
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_compose"), {
            "name": "School A", "body": "Hello {{name}}", "audience": "contacts", "action": "queue",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SMSRecipient.all_objects.count(), 1)
        self.assertEqual(SMSRecipient.all_objects.get().parent_id, self.parent_a.pk)
        self.assertNotContains(self.client.get(reverse("sms_contacts")), "B Parent")

    @override_settings(DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False)
    def test_live_mode_requires_real_consent_again(self):
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_compose"), {
            "name": "No consent", "body": "Hello", "audience": "contacts", "action": "queue",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(SMSCampaign.all_objects.count(), 0)
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Signed form")
        response = self.client.post(reverse("sms_compose"), {
            "name": "Allowed", "body": "Hello", "audience": "contacts", "action": "queue",
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(SMSCampaign.all_objects.get().development_only)

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_alternative_phone_is_included_if_primary_is_invalid(self):
        with school_context(self.a.pk):
            self.parent_a.phone = "invalid"
            self.parent_a.alternative_phone = "0755123456"
            self.parent_a.save()
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_compose"), {
            "name": "Alt", "body": "Hello", "audience": "contacts", "action": "queue",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SMSRecipient.all_objects.get().phone, "255755123456")

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_development_all_parent_preview_does_not_affect_class_filter(self):
        with school_context(self.a.pk):
            ParentGuardian.objects.create(full_name="Another parent", phone="0781234567")
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_compose"), {
            "name": "Form one", "body": "Class {{class}}", "audience": "class",
            "class_level": self.class_a.pk, "action": "preview",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["preview"]["eligible"], 1)

    @override_settings(
        DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=True,
        SCHOOLLINK_BEEM_API_KEY="test", SCHOOLLINK_BEEM_SECRET_KEY="test",
    )
    def test_development_campaign_can_never_be_sent_live(self):
        with school_context(self.a.pk):
            campaign = SMSCampaign.objects.create(
                name="Never submit", body="Hello", audience="contacts", development_only=True,
            )
            queue_campaign(campaign)
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form")
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="HILLCREST", approved_sender="HILLCREST",
            is_sender_approved=True, sending_enabled=True, available_credits=2,
        )
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            call_command("process_school_sms", school=self.a.pk, live=True, stdout=StringIO())
            provider.return_value.send.assert_not_called()
        self.assertEqual(SMSRecipient.all_objects.get().status, SMSRecipient.QUEUED)

    @override_settings(
        DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False,
        SCHOOLLINK_SMS_LIVE_ENABLED=True,
        SCHOOLLINK_SHARED_SMS_SENDER_MODE=True,
        SCHOOLLINK_DEFAULT_SMS_SENDER="SCHOOLLINK",
        SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED=True,
        SCHOOLLINK_BEEM_API_KEY="fake", SCHOOLLINK_BEEM_SECRET_KEY="fake",
    )
    def test_shared_sender_uses_only_the_school_own_credits(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True,
                                            source="Written permission")
            campaign_a = SMSCampaign.objects.create(name="A reminder", body="Hello", audience="contacts")
            queue_campaign(campaign_a)
        with school_context(self.b.pk):
            ParentSMSConsent.objects.create(parent=self.parent_b, has_consented=True,
                                            source="Written permission")
            campaign_b = SMSCampaign.objects.create(name="B reminder", body="Hello", audience="contacts")
            queue_campaign(campaign_b)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="SCHOOLLINK", approved_sender="SCHOOLLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=2,
        )
        SchoolSMSConfiguration.objects.create(
            school=self.b, requested_sender="SCHOOLLINK", approved_sender="SCHOOLLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=0,
        )
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            provider.return_value.send.return_value = "test-provider-ref"
            call_command("process_school_sms", school=self.a.pk, live=True, stdout=StringIO())
            with self.assertRaises(CommandError):
                call_command("process_school_sms", school=self.b.pk, live=True, stdout=StringIO())
            provider.return_value.send.assert_called_once()
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.a).available_credits, 1)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.b).available_credits, 0)
        self.assertEqual(SchoolSMSCreditMovement.objects.get(school=self.a).amount, -1)
        self.assertFalse(SchoolSMSCreditMovement.objects.filter(school=self.b).exists())
        self.assertEqual(SMSRecipient.all_objects.get(campaign=campaign_a).status, SMSRecipient.SUBMITTED)
        self.assertEqual(SMSRecipient.all_objects.get(campaign=campaign_b).status, SMSRecipient.QUEUED)

    @override_settings(
        DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False,
        SCHOOLLINK_SMS_LIVE_ENABLED=True,
        SCHOOLLINK_SHARED_SMS_SENDER_MODE=True,
        SCHOOLLINK_DEFAULT_SMS_SENDER="SCHOOLLINK",
        SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED=True,
        SCHOOLLINK_BEEM_API_KEY="fake", SCHOOLLINK_BEEM_SECRET_KEY="fake",
    )
    def test_send_now_submits_only_selected_campaign_for_own_school(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Signed")
            selected = SMSCampaign.objects.create(name="Parent SMS", body="Hello", audience="contacts")
            queue_campaign(selected)
            another = SMSCampaign.objects.create(name="Later", body="Later", audience="contacts")
            queue_campaign(another)
        with school_context(self.b.pk):
            ParentSMSConsent.objects.create(parent=self.parent_b, has_consented=True, source="Signed")
            other_school = SMSCampaign.objects.create(name="Other school", body="Private", audience="contacts")
            queue_campaign(other_school)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="SCHOOLLINK", approved_sender="SCHOOLLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=2,
        )
        SchoolSMSConfiguration.objects.create(
            school=self.b, requested_sender="SCHOOLLINK", approved_sender="SCHOOLLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=3,
        )
        self.client.force_login(self.user_a)
        url = reverse("sms_campaign_send_now", args=[selected.pk])
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            provider.return_value.send.return_value = "beem-test-reference"
            self.assertEqual(self.client.post(url, {"confirm_live": "yes", "limit": "5"}).status_code, 302)
            self.assertEqual(self.client.post(url, {"confirm_live": "yes", "limit": "5"}).status_code, 302)
            provider.return_value.send.assert_called_once()
        self.assertEqual(SMSRecipient.all_objects.get(campaign=selected).status, SMSRecipient.SUBMITTED)
        self.assertEqual(SMSRecipient.all_objects.get(campaign=another).status, SMSRecipient.QUEUED)
        self.assertEqual(SMSRecipient.all_objects.get(campaign=other_school).status, SMSRecipient.QUEUED)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.a).available_credits, 1)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.b).available_credits, 3)
        self.assertEqual(SchoolSMSCreditMovement.objects.filter(school=self.a).count(), 1)
        self.assertEqual(self.client.post(reverse("sms_campaign_send_now", args=[other_school.pk]),
                                          {"confirm_live": "yes"}).status_code, 404)

    @override_settings(
        DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False,
        SCHOOLLINK_SMS_LIVE_ENABLED=True,
        SCHOOLLINK_SHARED_SMS_SENDER_MODE=True,
        SCHOOLLINK_DEFAULT_SMS_SENDER="SCHOOLLINK",
        SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED=True,
        SCHOOLLINK_BEEM_API_KEY="fake", SCHOOLLINK_BEEM_SECRET_KEY="fake",
    )
    def test_send_now_blocks_preview_and_empty_credit_balance(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Signed")
            real = SMSCampaign.objects.create(name="Real", body="Hello", audience="contacts")
            queue_campaign(real)
            preview = SMSCampaign.objects.create(name="Preview", body="Hello", audience="contacts",
                                                 development_only=True)
            queue_campaign(preview)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="SCHOOLLINK", approved_sender="SCHOOLLINK",
            is_sender_approved=True, sending_enabled=True, available_credits=0,
        )
        self.client.force_login(self.user_a)
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            self.client.post(reverse("sms_campaign_send_now", args=[real.pk]), {"confirm_live": "yes"})
            self.client.post(reverse("sms_campaign_send_now", args=[preview.pk]), {"confirm_live": "yes"})
            provider.assert_not_called()
        self.assertEqual(SMSRecipient.all_objects.get(campaign=real).status, SMSRecipient.QUEUED)
        self.assertEqual(SMSRecipient.all_objects.get(campaign=preview).status, SMSRecipient.QUEUED)

    @override_settings(SCHOOLLINK_BEEM_API_KEY="fake", SCHOOLLINK_BEEM_SECRET_KEY="fake")
    def test_beem_provider_requires_code_100_and_valid_recipient(self):
        with patch("communications.services.urllib.request.urlopen") as urlopen:
            result = urlopen.return_value.__enter__.return_value
            result.read.return_value = json.dumps({
                "successful": True, "code": 100, "valid": 1, "request_id": "req-123",
            }).encode("utf-8")
            self.assertEqual(BeemSMSProvider().send(
                sender="WORLDLINK", phone="255712345678", body="Hello", recipient_id=1,
            ), "req-123")
            result.read.return_value = json.dumps({
                "successful": False, "code": 111, "valid": 0,
            }).encode("utf-8")
            with self.assertRaisesMessage(BeemSMSRejected, "sender name is not active"):
                BeemSMSProvider().send(
                    sender="WORLDLINK", phone="255712345678", body="Hello", recipient_id=1,
                )

    @override_settings(SCHOOLLINK_SMS_LIVE_ENABLED=True,
                       SCHOOLLINK_BEEM_API_KEY="fake", SCHOOLLINK_BEEM_SECRET_KEY="fake")
    def test_beem_explicit_http_rejection_refunds_only_this_school(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Signed")
            campaign = SMSCampaign.objects.create(name="Rejected", body="Hello", audience="contacts")
            queue_campaign(campaign)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="HILLCREST", approved_sender="HILLCREST",
            is_sender_approved=True, sending_enabled=True, available_credits=4,
        )
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            provider.return_value.send.side_effect = HTTPError(
                "https://apisms.beem.africa/v1/send", 400, "Bad Request", {},
                BytesIO(b'{"code":111,"message":"Invalid Sender ID"}'),
            )
            call_command("process_school_sms", school=self.a.pk, live=True, stdout=StringIO())
        item = SMSRecipient.all_objects.get(campaign=campaign)
        self.assertEqual(item.status, SMSRecipient.FAILED)
        self.assertIn("Beem code 111", item.error)
        self.assertNotIn("https:", item.error)
        self.assertEqual(SchoolSMSConfiguration.objects.get(school=self.a).available_credits, 4)
        self.assertEqual(list(SchoolSMSCreditMovement.objects.filter(school=self.a).values_list(
            "amount", flat=True)), [-1, 1])

    def test_can_queue_only_own_class_with_consent(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="School form")
            campaign = SMSCampaign.objects.create(name="Reminder", body="Hello {{student}}", audience="class", class_level=self.class_a)
            plan = queue_campaign(campaign)
            self.assertEqual(plan["eligible"], 1)
            self.assertEqual(SMSRecipient.objects.get().phone, "255712345678")
            with self.assertRaises(ValidationError):
                queue_campaign(campaign)
            with self.assertRaises(ValidationError):
                plan_recipients(school=self.a, audience="class", class_level=self.class_b, body="Hello")

    def test_school_cannot_view_another_campaign_or_edit_template(self):
        with school_context(self.b.pk):
            campaign = SMSCampaign.objects.create(name="Private valley", body="School news")
            template = SMSTemplate.objects.create(title="Valley only", body="Valley news")
        self.client.force_login(self.user_a)
        self.assertEqual(self.client.get(reverse("sms_campaign_detail", args=[campaign.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("sms_templates") + f"?edit={template.pk}").status_code, 404)
        self.assertNotContains(self.client.get(reverse("sms_home")), "Private valley")

    def test_cannot_create_campaign_using_another_schools_class(self):
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_compose"), {
            "name": "Wrong class", "body": "Hello", "audience": "class",
            "class_level": self.class_b.pk, "action": "queue",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(SMSCampaign.all_objects.count(), 0)

    def test_parent_from_other_school_cannot_be_consented(self):
        self.client.force_login(self.user_a)
        response = self.client.post(reverse("sms_update_consent", args=[self.parent_b.pk]), {
            "consent": "yes", "source": "Permission form",
        })
        self.assertEqual(response.status_code, 404)
        self.assertFalse(ParentSMSConsent.all_objects.exists())

    def test_consent_opt_out_and_recipient_preview(self):
        self.client.force_login(self.user_a)
        self.assertEqual(self.client.get(reverse("sms_home")).status_code, 200)
        self.assertEqual(self.client.get(reverse("sms_compose")).status_code, 200)
        self.assertEqual(self.client.post(reverse("sms_update_consent", args=[self.parent_a.pk]), {
            "consent": "yes", "source": "Signed paper form, 2026-11-18",
        }).status_code, 302)
        response = self.client.post(reverse("sms_compose"), {
            "name": "Parents", "body": "Hello {{name}}", "audience": "all", "action": "queue",
        })
        self.assertEqual(response.status_code, 302)
        item = SMSRecipient.all_objects.get()
        self.assertEqual(item.school_id, self.a.pk)
        self.assertEqual(item.status, "queued")
        self.assertEqual(self.client.post(reverse("sms_update_consent", args=[self.parent_a.pk]), {"consent": "no"}).status_code, 302)
        with school_context(self.a.pk):
            self.assertEqual(plan_recipients(school=self.a, body="Hello")["eligible"], 0)

    def test_sms_navigation_templates_and_sender_settings(self):
        self.client.force_login(self.user_a)
        for name in ("sms_home", "sms_compose", "sms_contacts", "sms_templates", "sms_settings"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 200, name)
            self.assertContains(response, "Parent SMS")
        response = self.client.post(reverse("sms_templates"), {
            "title": "Fee reminder", "body": "Hello {{name}}", "is_active": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SMSTemplate.all_objects.get().school_id, self.a.pk)
        response = self.client.post(reverse("sms_settings"), {"requested_sender": "HILLCREST"})
        self.assertEqual(response.status_code, 302)
        config = SchoolSMSConfiguration.objects.get(school=self.a)
        self.assertEqual(config.requested_sender, "HILLCREST")
        self.assertFalse(config.is_sender_approved)
        self.assertFalse(config.sending_enabled)

    def test_sender_request_cannot_be_approved_through_school_form(self):
        self.client.force_login(self.user_a)
        self.client.post(reverse("sms_settings"), {
            "requested_sender": "HILLCREST", "approved_sender": "HILLCREST",
            "is_sender_approved": "on", "sending_enabled": "on",
        })
        config = SchoolSMSConfiguration.objects.get(school=self.a)
        self.assertFalse(config.is_sender_approved)
        self.assertFalse(config.sending_enabled)

    def test_worker_is_read_only_without_live_flag(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form")
            campaign = SMSCampaign.objects.create(name="Dry", body="Hi")
            queue_campaign(campaign)
        output = StringIO()
        call_command("process_school_sms", school=self.a.pk, stdout=output)
        self.assertIn("DRY RUN", output.getvalue())
        self.assertEqual(SMSRecipient.all_objects.get().status, "queued")

    def test_worker_blocks_live_without_server_gate(self):
        from django.core.management.base import CommandError
        with self.assertRaisesMessage(CommandError, "SCHOOLLINK_SMS_LIVE_ENABLED=false"):
            call_command("process_school_sms", school=self.a.pk, live=True)

    @override_settings(
        SCHOOLLINK_SMS_LIVE_ENABLED=True,
        SCHOOLLINK_SHARED_SMS_SENDER_MODE=False,
        SCHOOLLINK_BEEM_API_KEY="test", SCHOOLLINK_BEEM_SECRET_KEY="test",
    )
    def test_individual_sender_is_also_blocked_at_zero_credits(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form")
            campaign = SMSCampaign.objects.create(name="No credit", body="Hello")
            queue_campaign(campaign)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="HILLCREST", approved_sender="HILLCREST",
            is_sender_approved=True, sending_enabled=True, available_credits=0,
        )
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            with self.assertRaisesMessage(CommandError, "no School Link SMS credits"):
                call_command("process_school_sms", school=self.a.pk, live=True)
            provider.return_value.send.assert_not_called()
        self.assertEqual(SMSRecipient.all_objects.get(campaign=campaign).status, SMSRecipient.QUEUED)
        self.assertFalse(SchoolSMSCreditMovement.objects.exists())

    @override_settings(SCHOOLLINK_SMS_LIVE_ENABLED=True, SCHOOLLINK_BEEM_API_KEY="test", SCHOOLLINK_BEEM_SECRET_KEY="test")
    def test_worker_checks_approval_and_consent_again_at_dispatch(self):
        from django.core.management.base import CommandError
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form")
            campaign = SMSCampaign.objects.create(name="No send", body="Hello")
            queue_campaign(campaign)
        with self.assertRaisesMessage(CommandError, "not enabled and approved"):
            call_command("process_school_sms", school=self.a.pk, live=True)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="HILLCREST", approved_sender="HILLCREST",
            is_sender_approved=True, sending_enabled=True, available_credits=2,
        )
        with school_context(self.a.pk):
            preference = ParentSMSConsent.objects.get(parent=self.parent_a)
            preference.has_consented = False
            preference.save()
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            call_command("process_school_sms", school=self.a.pk, live=True, stdout=StringIO())
            provider.return_value.send.assert_not_called()
        self.assertEqual(SMSRecipient.all_objects.get().status, SMSRecipient.SKIPPED)

    @override_settings(SCHOOLLINK_SMS_LIVE_ENABLED=True, SCHOOLLINK_BEEM_API_KEY="test", SCHOOLLINK_BEEM_SECRET_KEY="test")
    def test_worker_uses_correct_approved_sender_and_never_marks_delivered(self):
        with school_context(self.a.pk):
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form")
            campaign = SMSCampaign.objects.create(name="Safe", body="Hello")
            queue_campaign(campaign)
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="HILLCREST", approved_sender="HILLCREST",
            is_sender_approved=True, sending_enabled=True, available_credits=2,
        )
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            provider.return_value.send.return_value = "REF-1"
            call_command("process_school_sms", school=self.a.pk, live=True, stdout=StringIO())
            self.assertEqual(provider.return_value.send.call_args.kwargs["sender"], "HILLCREST")
        item = SMSRecipient.all_objects.get()
        self.assertEqual(item.status, SMSRecipient.SUBMITTED)
        self.assertEqual(item.provider_reference, "REF-1")
        self.assertEqual(SMSCampaign.all_objects.get(pk=campaign.pk).status, SMSCampaign.COMPLETED)

    def test_automation_rules_start_disabled_and_are_per_school(self):
        with school_context(self.a.pk):
            rules_a = get_school_rules(self.a)
            self.assertEqual(len(rules_a), 3)
            self.assertEqual({rule.event_key for rule in rules_a}, {
                SMSAutomationRule.ABSENT, SMSAutomationRule.FEE_DUE,
                SMSAutomationRule.RESULT_PUBLISHED,
            })
            self.assertFalse(any(rule.is_enabled for rule in rules_a))
            self.assertEqual(SMSAutomationRule.objects.count(), 3)
        with school_context(self.b.pk):
            self.assertEqual(SMSAutomationRule.objects.count(), 0)
            rules_b = get_school_rules(self.b)
            self.assertTrue(all(rule.school_id == self.b.pk for rule in rules_b))
        with school_context(self.a.pk):
            self.assertEqual(SMSAutomationRule.objects.count(), 3)

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_automated_absence_queue_is_scoped_and_idempotent(self):
        today = date(2026, 11, 18)
        with school_context(self.a.pk):
            rule = get_school_rules(self.a)[0]
            rule.is_enabled = True
            rule.save()
            StudentAttendance.objects.create(student=self.student_a, date=today, status="absent")
        with school_context(self.b.pk):
            StudentAttendance.objects.create(student=self.student_b, date=today, status="absent")
        with school_context(self.a.pk):
            plan = plan_automation(self.a, rule, today)
            self.assertEqual(plan["eligible"], 1)
            self.assertEqual(plan["events"], 1)
            self.assertFalse(SMSCampaign.objects.exists())
            queue_automation(self.a, rule, today, created_by=self.user_a)
            self.assertEqual(queue_automation(self.a, rule, today)["eligible"], 0)
            self.assertEqual(SMSAutomationEvent.objects.count(), 1)
            self.assertEqual(SMSRecipient.objects.count(), 1)
            self.assertTrue(SMSCampaign.objects.get().development_only)
            self.assertIn("Hillcrest Primary", SMSRecipient.objects.get().body)
            self.assertNotIn("Valley Academy", SMSRecipient.objects.get().body)
        self.assertEqual(SMSRecipient.all_objects.filter(school=self.b).count(), 0)

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_siblings_with_same_parent_get_one_combined_message(self):
        today = date(2026, 11, 18)
        with school_context(self.a.pk):
            sibling = Student.objects.create(
                admission_number="A03", first_name="Young", last_name="Child", gender="female",
                class_level=self.class_a, parent_guardian=self.parent_a,
            )
            StudentAttendance.objects.create(student=self.student_a, date=today, status="absent")
            StudentAttendance.objects.create(student=sibling, date=today, status="absent")
            rule = get_school_rules(self.a)[0]
            rule.is_enabled = True
            rule.save()
            preview = plan_automation(self.a, rule, today)
            self.assertEqual(preview["eligible"], 1)
            self.assertEqual(preview["events"], 2)
            queue_automation(self.a, rule, today)
            self.assertEqual(SMSRecipient.objects.count(), 1)
            self.assertEqual(SMSAutomationEvent.objects.count(), 2)
            self.assertIn("Young Child", SMSRecipient.objects.get().body)
            self.assertIn("A Child", SMSRecipient.objects.get().body)
            self.assertTrue(SMSRecipient.objects.get().body.startswith("Hillcrest Primary\n"))
            self.assertEqual(SMSRecipient.objects.get().body.count("Hillcrest Primary\n"), 1)

    @override_settings(DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False)
    def test_fee_reminder_requires_consent_and_uses_outstanding_balance(self):
        today = date(2026, 11, 18)
        with school_context(self.a.pk):
            academic_year = AcademicYear.objects.create(
                name="2026", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            )
            invoice = StudentInvoice.objects.create(
                student=self.student_a, academic_year=academic_year, invoice_number="INV-A1",
                total_amount=Decimal("150000.00"), due_date=today + timedelta(days=3),
            )
            FeePayment.objects.create(invoice=invoice, receipt_number="REC-A1", amount=Decimal("50000.00"))
            rule = get_school_rules(self.a)[1]
            rule.is_enabled = True
            rule.save()
            self.assertEqual(plan_automation(self.a, rule, today)["not_consented"], 1)
            self.assertEqual(plan_automation(self.a, rule, today)["eligible"], 0)
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Parent consent form")
            preview = plan_automation(self.a, rule, today)
            self.assertEqual(preview["eligible"], 1)
            self.assertIn("100,000", preview["recipients"][0]["body"])
            queue_automation(self.a, rule, today)
            self.assertFalse(SMSCampaign.objects.get().development_only)
            self.assertEqual(SMSRecipient.objects.get().school_id, self.a.pk)

    def test_automation_rule_from_another_school_cannot_be_edited_or_queued(self):
        with school_context(self.b.pk):
            other_rule = get_school_rules(self.b)[0]
        self.client.force_login(self.user_a)
        for action in ("save", "queue"):
            response = self.client.post(reverse("sms_automations"), {
                "rule_id": other_rule.pk, "action": action,
                "run_date": "2026-11-18",
                f"rule-{other_rule.pk}-is_enabled": "on",
                f"rule-{other_rule.pk}-days_before_due": "3",
                f"rule-{other_rule.pk}-body": "Leak {{name}}",
            })
            self.assertEqual(response.status_code, 404)
        self.assertFalse(SMSAutomationRule.all_objects.get(pk=other_rule.pk).is_enabled)
        self.assertFalse(SMSAutomationEvent.all_objects.exists())

    def test_automation_dashboard_shows_only_own_rules_and_dropdown_script(self):
        with school_context(self.b.pk):
            other_rule = get_school_rules(self.b)[0]
            other_rule.body = "VALLEY_PRIVATE_AUTOMATION_BODY"
            other_rule.save()
        self.client.force_login(self.user_a)
        response = self.client.get(reverse("sms_automations"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "searchable_selects.js")
        self.assertContains(response, "Automatic Notifications")
        self.assertNotContains(response, "VALLEY_PRIVATE_AUTOMATION_BODY")
        self.assertEqual(SMSAutomationRule.all_objects.filter(school=self.a).count(), 3)

    @override_settings(DEBUG=True, SCHOOLLINK_SMS_DEVELOPMENT_MODE=True, SCHOOLLINK_SMS_LIVE_ENABLED=False)
    def test_automation_preview_command_read_only_queue_idempotent(self):
        today = date(2026, 11, 18)
        with school_context(self.a.pk):
            rule = get_school_rules(self.a)[0]
            rule.is_enabled = True
            rule.save()
            StudentAttendance.objects.create(student=self.student_a, date=today, status="absent")
        out = StringIO()
        call_command("prepare_school_sms_automations", school=self.a.pk, run_date="2026-11-18", stdout=out)
        self.assertIn("NO SMS SENT", out.getvalue())
        self.assertFalse(SMSCampaign.all_objects.exists())
        call_command("prepare_school_sms_automations", school=self.a.pk, run_date="2026-11-18", queue=True, stdout=StringIO())
        call_command("prepare_school_sms_automations", school=self.a.pk, run_date="2026-11-18", queue=True, stdout=StringIO())
        self.assertEqual(SMSRecipient.all_objects.count(), 1)
        self.assertEqual(SMSCampaign.all_objects.count(), 1)

    def test_school_automation_rule_form_rejects_unknown_placeholder(self):
        self.client.force_login(self.user_a)
        self.client.get(reverse("sms_automations"))
        rule = SMSAutomationRule.all_objects.get(school=self.a, event_key="student_absent")
        response = self.client.post(reverse("sms_automations"), {
            "action": "save", "rule_id": rule.pk,
            f"rule-{rule.pk}-is_enabled": "on",
            f"rule-{rule.pk}-days_before_due": "3",
            f"rule-{rule.pk}-body": "Secret {{user.password}}",
        })
        self.assertEqual(response.status_code, 200)
        rule.refresh_from_db()
        self.assertFalse(rule.is_enabled)

    def test_searchable_campaign_class_is_always_school_scoped(self):
        from .forms import SMSCampaignForm
        with school_context(self.a.pk):
            form = SMSCampaignForm()
            self.assertNotIn("automatic", [choice[0] for choice in form.fields["audience"].choices])
            self.assertIn(self.class_a, form.fields["class_level"].queryset)
            self.assertNotIn(self.class_b, form.fields["class_level"].queryset)
        with school_context(self.b.pk):
            form = SMSCampaignForm()
            self.assertIn(self.class_b, form.fields["class_level"].queryset)
            self.assertNotIn(self.class_a, form.fields["class_level"].queryset)

    @override_settings(
        DEBUG=False, SCHOOLLINK_SMS_DEVELOPMENT_MODE=False,
        SCHOOLLINK_SMS_LIVE_ENABLED=True,
        SCHOOLLINK_BEEM_API_KEY="test", SCHOOLLINK_BEEM_SECRET_KEY="test",
    )
    def test_shared_phone_opt_out_blocks_entire_automatic_message_at_dispatch(self):
        today = date(2026, 11, 18)
        with school_context(self.a.pk):
            another_parent = ParentGuardian.objects.create(full_name="Other Guardian", phone="0712345678")
            another_student = Student.objects.create(
                admission_number="A04", first_name="Other", last_name="Child", gender="female",
                class_level=self.class_a, parent_guardian=another_parent,
            )
            for student in (self.student_a, another_student):
                StudentAttendance.objects.create(student=student, date=today, status="absent")
            ParentSMSConsent.objects.create(parent=self.parent_a, has_consented=True, source="Form")
            other_consent = ParentSMSConsent.objects.create(parent=another_parent, has_consented=True, source="Form")
            rule = get_school_rules(self.a)[0]
            rule.is_enabled = True
            rule.save()
            queue_automation(self.a, rule, today)
            self.assertEqual(SMSAutomationEvent.objects.count(), 2)
            self.assertEqual(SMSRecipient.objects.count(), 1)
            other_consent.has_consented = False
            other_consent.save()
        SchoolSMSConfiguration.objects.create(
            school=self.a, requested_sender="HILLCREST", approved_sender="HILLCREST",
            is_sender_approved=True, sending_enabled=True, available_credits=2,
        )
        with patch("communications.management.commands.process_school_sms.BeemSMSProvider") as provider:
            call_command("process_school_sms", school=self.a.pk, live=True, stdout=StringIO())
            provider.return_value.send.assert_not_called()
        self.assertEqual(SMSRecipient.all_objects.get().status, SMSRecipient.SKIPPED)
