"""Phase 13: website-quality subscription cards remain safe and school-scoped."""

from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from accounts.models import SchoolMembership
from schools.models import SchoolProfile, SchoolSubscription, SubscriptionPlan


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class SubscriptionCardPresentationTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="River Academy")
        SchoolProfile.objects.create(name="Hill Academy")
        self.admin = User.objects.create_user("river_admin", password="Strong-Test-Pass-123")
        SchoolMembership.objects.create(school=self.school, user=self.admin, role="admin")
        self.owner = User.objects.create_superuser("schoollink_owner", "owner@example.com", "Strong-Test-Pass-123")
        call_command("seed_schoollink_plans", apply=True, stdout=StringIO())

    def test_platform_shows_clean_cards_with_edit_links_and_both_billing_cycles(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("platform_plans"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="sl-pricing-grid"')
        self.assertContains(response, 'data-slp-switch="annual"')
        self.assertContains(response, 'data-slp-price="monthly"')
        self.assertContains(response, 'data-slp-price="annual"')
        self.assertContains(response, "TZS 490,000")
        self.assertContains(response, "TZS 1,190,000")
        self.assertContains(response, "Custom pricing")
        self.assertNotContains(response, 'class="sl-pricing-action" href="/checkout')
        self.assertContains(response, reverse("platform_plan_edit", args=[SubscriptionPlan.objects.get(code="starter").pk]))

    def test_school_sees_its_current_plan_without_edit_controls(self):
        starter = SubscriptionPlan.objects.get(code="starter")
        SchoolSubscription.objects.create(
            school=self.school, plan=starter, status="active", starts_on=timezone.localdate(),
            ends_on=timezone.localdate() + timedelta(days=29),
        )
        self.client.force_login(self.admin)
        response = self.client.get(reverse("school_subscription_status"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your current plan")
        self.assertContains(response, "Compare all plans in a table")
        self.assertNotContains(response, "Manage plan")

    def test_swahili_pricing_labels_are_compiled(self):
        with translation.override("sw"):
            self.assertEqual(str(translation.gettext("A plan for every school.")), "Mpango kwa kila shule.")
            self.assertEqual(str(translation.gettext("Billed once per year")), "Hulipiwa mara moja kwa mwaka")
