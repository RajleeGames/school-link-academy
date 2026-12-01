"""Phase 6: approval-only onboarding, subscriptions and safe school boundaries."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SchoolMembership
from schools.models import (
    SchoolApplication, SchoolProfile, SchoolSubscription, SchoolSubscriptionPayment,
    SubscriptionPlan,
)
from schools.platform_services import subscription_access


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class PhaseSixPlatformTests(TestCase):
    def setUp(self):
        self.a = SchoolProfile.objects.create(name="North School")
        self.b = SchoolProfile.objects.create(name="South School")
        self.school_admin = User.objects.create_user("north_admin", password="North-School-Password-123")
        SchoolMembership.objects.create(school=self.a, user=self.school_admin, role="admin")
        self.platform = User.objects.create_superuser("worldlink_owner", "owner@example.com", "Long-Superuser-Test-Password-123")
        self.plan = SubscriptionPlan.objects.create(
            code="starter", name="Starter", monthly_price=Decimal("25000.00"),
        )

    def test_platform_dashboard_and_details_require_superuser(self):
        urls = [
            reverse("platform_dashboard"), reverse("platform_school_detail", args=[self.b.pk]),
            reverse("platform_plans"), reverse("platform_plan_create"),
            reverse("platform_applications"), reverse("platform_subscription_create", args=[self.b.pk]),
            reverse("platform_payment_create", args=[self.b.pk]),
        ]
        self.client.force_login(self.school_admin)
        for path in urls:
            self.assertEqual(self.client.get(path).status_code, 403, path)
        self.client.force_login(self.platform)
        for path in urls:
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertContains(self.client.get(reverse("platform_dashboard") + "?q=South"), "South School")
        self.assertNotContains(self.client.get(reverse("platform_dashboard") + "?q=South"), "North School")

    def test_plan_creation_is_platform_only_and_no_billing(self):
        self.client.force_login(self.school_admin)
        self.assertEqual(self.client.post(reverse("platform_plan_create"), {
            "code": "enterprise", "name": "Enterprise", "monthly_price": 75000,
        }).status_code, 403)
        self.client.force_login(self.platform)
        response = self.client.post(reverse("platform_plan_create"), {
            "code": "enterprise", "name": "Enterprise", "monthly_price": 75000,
            "is_active": "on", "includes_parent_sms": "on",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SubscriptionPlan.objects.get(code="enterprise").monthly_price, 75000)
        self.assertFalse(SchoolSubscriptionPayment.objects.exists())

    def test_subscriptions_are_scoped_and_previous_records_preserved_on_renewal(self):
        self.client.force_login(self.platform)
        today = timezone.localdate()
        payload = {
            "plan": self.plan.pk, "status": "trial", "starts_on": today.isoformat(),
            "ends_on": (today + timedelta(days=7)).isoformat(), "grace_days": 7,
        }
        self.assertEqual(self.client.post(reverse("platform_subscription_create", args=[self.a.pk]), payload).status_code, 302)
        old = SchoolSubscription.objects.get(school=self.a)
        payload["status"] = "active"
        payload["ends_on"] = (today + timedelta(days=30)).isoformat()
        self.assertEqual(self.client.post(reverse("platform_subscription_create", args=[self.a.pk]), payload).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(old.status, "replaced")
        self.assertEqual(SchoolSubscription.objects.filter(school=self.a).count(), 2)
        self.assertEqual(subscription_access(self.a)["subscription"].status, "active")
        self.assertEqual(subscription_access(self.b)["state"], "legacy")

    def test_cross_school_subscription_payment_is_rejected(self):
        sub = SchoolSubscription.objects.create(
            school=self.a, plan=self.plan, starts_on=date(2026, 11, 1),
        )
        self.client.force_login(self.platform)
        response = self.client.post(reverse("platform_payment_create", args=[self.b.pk]), {
            "subscription": sub.pk, "amount": "10000", "paid_on": "2026-11-18",
            "method": "bank", "reference": "BANK-ONE",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SchoolSubscriptionPayment.objects.exists())
        with self.assertRaises(ValidationError):
            SchoolSubscriptionPayment.objects.create(
                school=self.b, subscription=sub, amount=10000,
                paid_on=date(2026, 11, 18), method="bank", reference="BANK-TWO",
            )

    def test_subscription_grace_then_non_destructive_read_only(self):
        past = date(2026, 11, 18)
        sub = SchoolSubscription.objects.create(
            school=self.a, plan=self.plan, status="active", starts_on=past - timedelta(days=35),
            ends_on=past - timedelta(days=3), grace_days=7,
        )
        self.assertEqual(subscription_access(self.a, today=past)["state"], "grace")
        self.assertEqual(subscription_access(self.a, today=past + timedelta(days=5))["state"], "read_only")
        self.assertTrue(SchoolProfile.objects.filter(pk=self.a.pk).exists())
        self.assertTrue(SchoolSubscription.objects.filter(pk=sub.pk).exists())

    @override_settings(SCHOOLLINK_SUBSCRIPTION_ENFORCEMENT_ENABLED=True)
    def test_expired_school_cannot_write_but_other_school_remains_available(self):
        expired = SchoolSubscription.objects.create(
            school=self.a, plan=self.plan, status="expired", starts_on=date(2026, 10, 1),
            ends_on=date(2026, 11, 1),
        )
        self.client.force_login(self.school_admin)
        self.assertEqual(self.client.get(reverse("school_subscription_status")).status_code, 200)
        self.assertEqual(self.client.post(reverse("student_create"), {}).status_code, 403)
        self.assertTrue(SchoolSubscription.objects.filter(pk=expired.pk).exists())
        self.assertTrue(SchoolProfile.objects.get(pk=self.a.pk).is_active)
        self.assertEqual(self.client.get(reverse("student_list")).status_code, 200)

    def test_suspension_requires_exact_school_confirmation(self):
        self.client.force_login(self.platform)
        url = reverse("platform_school_status", args=[self.a.pk])
        self.client.post(url, {"action": "suspend", "confirm_name": "Wrong School"})
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)
        self.client.post(url, {"action": "suspend", "confirm_name": self.a.name})
        self.a.refresh_from_db()
        self.assertFalse(self.a.is_active)
        self.client.post(url, {"action": "activate", "confirm_name": self.a.name})
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)

    @override_settings(SCHOOLLINK_PUBLIC_SCHOOL_APPLICATIONS_ENABLED=True)
    def test_public_request_does_not_create_a_school_or_account(self):
        form = {
            "school_name": "East High", "short_name": "East",
            "school_type": "secondary", "school_mode": "day", "school_email": "east@example.com",
            "contact_name": "Mwana Teacher", "contact_email": "teacher@example.com",
            "contact_phone": "0712345678", "requested_username": "east_school_admin",
        }
        response = self.client.post(reverse("public_school_apply"), form)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(SchoolApplication.objects.filter(status="pending").count(), 1)
        self.assertFalse(SchoolProfile.objects.filter(name="East High").exists())
        self.assertFalse(User.objects.filter(username="east_school_admin").exists())
        self.client.post(reverse("public_school_apply"), form)
        self.assertEqual(SchoolApplication.objects.filter(contact_email="teacher@example.com").count(), 1)

    def test_public_registration_is_disabled_by_default(self):
        self.assertEqual(self.client.get(reverse("public_school_apply")).status_code, 404)

    def test_only_superuser_can_review_and_approve_one_application(self):
        app = SchoolApplication.objects.create(
            school_name="East High", school_type="secondary", school_mode="day",
            school_email="east@example.com", contact_name="Mwana Teacher",
            contact_email="teacher@example.com", contact_phone="0712345678",
            requested_username="east_admin",
        )
        url = reverse("platform_application_review", args=[app.pk])
        self.client.force_login(self.school_admin)
        self.assertEqual(self.client.post(url, {"action": "approve", "admin_password": "Strong-Password-123"}).status_code, 403)
        self.client.force_login(self.platform)
        self.assertEqual(self.client.post(url, {"action": "approve", "admin_password": "short"}).status_code, 200)
        self.assertEqual(self.client.post(url, {"action": "approve", "admin_password": "Strong-Password-123"}).status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, SchoolApplication.APPROVED)
        self.assertIsNotNone(app.linked_school_id)
        self.assertEqual(SchoolMembership.objects.get(school_id=app.linked_school_id, user__username="east_admin").role, "admin")
        self.assertTrue(User.objects.get(username="east_admin").account_profile.must_change_password)
        self.assertEqual(self.client.post(url, {"action": "approve", "admin_password": "Strong-Password-123"}).status_code, 200)
        self.assertEqual(SchoolProfile.objects.filter(name="East High").count(), 1)

    @override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=False)
    def test_safe_mode_blocks_approving_new_school(self):
        app = SchoolApplication.objects.create(
            school_name="East High", school_type="secondary", school_mode="day",
            school_email="east@example.com", contact_name="Mwana Teacher",
            contact_email="teacher@example.com", contact_phone="0712345678",
            requested_username="east_admin",
        )
        self.client.force_login(self.platform)
        response = self.client.post(reverse("platform_application_review", args=[app.pk]), {
            "action": "approve", "admin_password": "Strong-Password-123",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="east_admin").exists())
        self.assertEqual(SchoolApplication.objects.get(pk=app.pk).status, SchoolApplication.PENDING)
