"""Phase 12: safe subscription catalog examples and custom enterprise quotes."""

from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SchoolMembership
from schools.models import SchoolProfile, SchoolSubscription, SchoolSubscriptionPayment, SubscriptionPlan


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class PhaseTwelvePlanCatalogTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="Demo Academy")
        SchoolProfile.objects.create(name="Other Academy")
        self.admin = User.objects.create_user("demo_admin", password="Strong-Demo-Pass-123")
        SchoolMembership.objects.update_or_create(
            school=self.school, user=self.admin, defaults={"role": "admin"}
        )
        self.platform = User.objects.create_superuser("platform", "platform@example.com", "Strong-Platform-Pass-123")

    def test_preview_has_no_database_writes(self):
        output = StringIO()
        call_command("seed_schoollink_plans", stdout=output)
        self.assertIn("Preview only", output.getvalue())
        self.assertIn("Request Quotation", output.getvalue())
        self.assertFalse(SubscriptionPlan.objects.exists())
        self.assertFalse(SchoolSubscription.objects.exists())

    def test_apply_creates_three_tiers_and_is_idempotent(self):
        call_command("seed_schoollink_plans", apply=True, stdout=StringIO())
        self.assertEqual(SubscriptionPlan.objects.count(), 3)
        starter = SubscriptionPlan.objects.get(code="starter")
        professional = SubscriptionPlan.objects.get(code="professional")
        enterprise = SubscriptionPlan.objects.get(code="enterprise")
        self.assertEqual(starter.monthly_price, Decimal("49000.00"))
        self.assertEqual(starter.annual_price, Decimal("490000.00"))
        self.assertEqual(starter.student_limit, 250)
        self.assertFalse(starter.includes_homework)
        self.assertEqual(professional.monthly_price, Decimal("119000.00"))
        self.assertEqual(professional.annual_price, Decimal("1190000.00"))
        self.assertTrue(professional.includes_homework)
        self.assertFalse(professional.includes_payroll)
        self.assertTrue(enterprise.requires_quote)
        self.assertIsNone(enterprise.student_limit)
        self.assertTrue(enterprise.includes_payroll)
        call_command("seed_schoollink_plans", apply=True, stdout=StringIO())
        self.assertEqual(SubscriptionPlan.objects.count(), 3)
        self.assertFalse(SchoolSubscription.objects.exists())
        self.assertFalse(SchoolSubscriptionPayment.objects.exists())

    def test_existing_customized_plan_is_never_overwritten(self):
        SubscriptionPlan.objects.create(code="starter", name="Old Custom Starter", monthly_price=Decimal("73500.00"),
                                        student_limit=99, annual_discount_months=0)
        output = StringIO()
        call_command("seed_schoollink_plans", apply=True, stdout=output)
        old = SubscriptionPlan.objects.get(code="starter")
        self.assertEqual(old.name, "Old Custom Starter")
        self.assertEqual(old.monthly_price, Decimal("73500.00"))
        self.assertEqual(old.student_limit, 99)
        self.assertEqual(old.annual_discount_months, 0)
        self.assertIn("Kept 1 existing plan", output.getvalue())

    def test_enterprise_price_is_quotation_not_zero_in_school_ui(self):
        call_command("seed_schoollink_plans", apply=True, stdout=StringIO())
        self.client.force_login(self.admin)
        response = self.client.get(reverse("school_subscription_status"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Request Quotation")
        self.assertNotContains(response, "TZS 0")

    def test_custom_quote_is_required_and_saved_only_as_quote(self):
        call_command("seed_schoollink_plans", apply=True, stdout=StringIO())
        self.client.force_login(self.platform)
        enterprise = SubscriptionPlan.objects.get(code="enterprise")
        data = {
            "plan": enterprise.pk, "billing_cycle": "annual", "status": "active",
            "starts_on": timezone.localdate().isoformat(), "grace_days": "7",
        }
        url = reverse("platform_subscription_create", args=[self.school.pk])
        rejected = self.client.post(url, data)
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "Enter the agreed positive quotation")
        self.assertFalse(SchoolSubscription.objects.exists())

        data["quoted_amount"] = "1,250,000"
        accepted = self.client.post(url, data)
        self.assertEqual(accepted.status_code, 302)
        contract = SchoolSubscription.objects.get(school=self.school)
        self.assertEqual(contract.quoted_amount, Decimal("1250000.00"))
        self.assertEqual(contract.billing_cycle, "annual")
        self.assertGreaterEqual(contract.ends_on, timezone.localdate() + timedelta(days=364))
        self.assertFalse(SchoolSubscriptionPayment.objects.exists())
