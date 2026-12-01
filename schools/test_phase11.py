"""Phase 11: subscriptions are quoted and restricted without collecting money."""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SchoolMembership
from academics.models import ClassLevel
from schools.forms import PlatformPlanForm
from schools.models import SchoolBranch, SchoolProfile, SchoolSubscription, SchoolSubscriptionPayment, SubscriptionPlan
from schools.platform_services import feature_enabled, last_day_of_billing_period
from students.models import ParentGuardian, Student
from staff.models import StaffProfile


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class PhaseElevenSubscriptionsTests(TestCase):
    def setUp(self):
        self.school_a = SchoolProfile.objects.create(name="North School")
        self.school_b = SchoolProfile.objects.create(name="South School")
        self.admin_a = User.objects.create_user("north_admin", password="Strong-Teacher-Pass-123")
        self.admin_b = User.objects.create_user("south_admin", password="Strong-Teacher-Pass-123")
        SchoolMembership.objects.create(school=self.school_a, user=self.admin_a, role="admin")
        SchoolMembership.objects.create(school=self.school_b, user=self.admin_b, role="admin")
        self.platform = User.objects.create_superuser("worldlink_owner", "owner@example.com", "Strong-Platform-Pass-123")
        self.starter = SubscriptionPlan.objects.create(
            code="starter", name="Starter", monthly_price=Decimal("49000.00"),
            student_limit=1, staff_limit=1, branch_limit=1,
            includes_homework=False, includes_parent_sms=False,
        )

    def test_annual_two_month_discount_and_zero_discount(self):
        self.assertEqual(self.starter.annual_price, Decimal("490000.00"))
        self.assertEqual(self.starter.annual_savings, Decimal("98000.00"))
        self.starter.annual_discount_months = 0
        self.assertEqual(self.starter.annual_price, Decimal("588000.00"))

    def test_discount_form_validates_range_and_defaults_legacy_posts(self):
        payload = {"code": "second", "name": "Another", "monthly_price": "10000", "is_active": "on"}
        form = PlatformPlanForm(payload)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().annual_discount_months, 2)
        payload["annual_discount_months"] = "12"
        form = PlatformPlanForm(payload)
        self.assertFalse(form.is_valid())
        self.assertIn("annual_discount_months", form.errors)

    def test_end_dates_are_inclusive_and_handle_leap_year(self):
        self.assertEqual(last_day_of_billing_period(date(2026, 11, 18), "monthly"), date(2026, 12, 17))
        self.assertEqual(last_day_of_billing_period(date(2026, 11, 18), "annual"), date(2027, 11, 17))
        self.assertEqual(last_day_of_billing_period(date(2024, 2, 29), "annual"), date(2025, 2, 27))

    def test_annual_contract_quote_is_snapshotted_without_payment(self):
        self.client.force_login(self.platform)
        response = self.client.post(reverse("platform_subscription_create", args=[self.school_a.pk]), {
            "plan": self.starter.pk, "billing_cycle": "annual", "status": "active",
            "starts_on": timezone.localdate().isoformat(), "ends_on": "", "grace_days": 7,
        })
        self.assertEqual(response.status_code, 302)
        contract = SchoolSubscription.objects.get(school=self.school_a)
        self.assertEqual(contract.quoted_amount, Decimal("490000.00"))
        self.assertEqual(contract.billing_cycle, "annual")
        self.assertEqual(contract.ends_on, last_day_of_billing_period(timezone.localdate(), "annual"))
        self.assertFalse(SchoolSubscriptionPayment.objects.exists())
        self.starter.monthly_price = Decimal("99000.00")
        self.starter.save(update_fields=["monthly_price"])
        contract.refresh_from_db()
        self.assertEqual(contract.quoted_amount, Decimal("490000.00"))

    def test_monthly_and_trial_contract_quotes(self):
        self.client.force_login(self.platform)
        data = {"plan": self.starter.pk, "billing_cycle": "monthly", "status": "active",
                "starts_on": timezone.localdate().isoformat(), "grace_days": 7}
        self.assertEqual(self.client.post(reverse("platform_subscription_create", args=[self.school_a.pk]), data).status_code, 302)
        contract = SchoolSubscription.objects.get(school=self.school_a)
        self.assertEqual(contract.quoted_amount, Decimal("49000.00"))
        data["status"] = "trial"
        self.assertEqual(self.client.post(reverse("platform_subscription_create", args=[self.school_a.pk]), data).status_code, 302)
        self.assertEqual(SchoolSubscription.objects.filter(school=self.school_a).count(), 2)
        self.assertEqual(SchoolSubscription.objects.filter(school=self.school_a, status="trial").first().quoted_amount, 0)

    @override_settings(SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=True)
    def test_optional_module_is_blocked_only_for_own_school(self):
        SchoolSubscription.objects.create(school=self.school_a, plan=self.starter, status="active",
                                          starts_on=date(2026, 1, 1), ends_on=date(2027, 1, 1))
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("homework_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("student_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("school_subscription_status")).status_code, 200)
        self.client.force_login(self.admin_b)
        self.assertNotEqual(self.client.get(reverse("homework_list")).status_code, 403)
        self.assertTrue(feature_enabled(self.school_b, "homework"))

    @override_settings(SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=True)
    def test_active_branch_limit_blocks_addition_without_affecting_other_school(self):
        SchoolSubscription.objects.create(school=self.school_a, plan=self.starter, status="active",
                                          starts_on=date(2026, 1, 1), ends_on=date(2027, 1, 1))
        SchoolBranch.objects.create(school=self.school_a, name="Main", code="MAIN", is_active=True)
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.post(reverse("school_branch_create"), {
            "name": "Second", "code": "SECOND", "is_active": "on"
        }).status_code, 403)
        self.client.force_login(self.admin_b)
        self.assertNotEqual(self.client.post(reverse("school_branch_create"), {
            "name": "South Main", "code": "SMAIN", "is_active": "on"
        }).status_code, 403)

    @override_settings(SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=True)
    def test_student_limit_counts_active_students_and_blocks_reactivation(self):
        SchoolSubscription.objects.create(school=self.school_a, plan=self.starter, status="active",
                                          starts_on=date(2026, 1, 1), ends_on=date(2027, 1, 1))
        level = ClassLevel.objects.create(school=self.school_a, name="Form One")
        parent = ParentGuardian.objects.create(school=self.school_a, full_name="Mama A", phone="0712345678")
        one = Student.objects.create(school=self.school_a, first_name="Alpha", last_name="One",
                                     admission_number="A1", gender="male", class_level=level,
                                     parent_guardian=parent, status="active")
        two = Student.objects.create(school=self.school_a, first_name="Beta", last_name="Two",
                                     admission_number="A2", gender="female", class_level=level,
                                     parent_guardian=parent, status="inactive")
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.post(reverse("student_create"), {"status": "active"}).status_code, 403)
        self.assertEqual(self.client.post(reverse("student_update", args=[two.pk]), {"status": "active"}).status_code, 403)
        self.assertNotEqual(self.client.post(reverse("student_update", args=[one.pk]), {"status": "active"}).status_code, 403)
        self.assertNotEqual(self.client.post(reverse("student_create"), {"status": "inactive"}).status_code, 403)

    @override_settings(SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=True)
    def test_another_schools_students_never_count_toward_this_limit(self):
        SchoolSubscription.objects.create(school=self.school_a, plan=self.starter, status="active",
                                          starts_on=date(2026, 1, 1), ends_on=date(2027, 1, 1))
        level_b = ClassLevel.objects.create(school=self.school_b, name="Form Two")
        parent_b = ParentGuardian.objects.create(school=self.school_b, full_name="Mama B", phone="0787654321")
        Student.objects.create(school=self.school_b, first_name="South", last_name="Student",
                               admission_number="S1", gender="female", class_level=level_b,
                               parent_guardian=parent_b, status="active")
        self.client.force_login(self.admin_a)
        self.assertNotEqual(self.client.post(reverse("student_create"), {"status": "active"}).status_code, 403)

    @override_settings(SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=True)
    def test_model_saves_also_respect_staff_and_branch_capacity(self):
        SchoolSubscription.objects.create(school=self.school_a, plan=self.starter, status="active",
                                          starts_on=date(2026, 1, 1), ends_on=date(2027, 1, 1))
        SchoolBranch.objects.create(school=self.school_a, name="Main", code="M", is_active=True)
        with self.assertRaises(ValidationError):
            SchoolBranch.objects.create(school=self.school_a, name="Second", code="S", is_active=True)
        StaffProfile.objects.create(school=self.school_a, staff_id="A1", first_name="Alpha",
                                    last_name="One", gender="male", phone="0712345678", status="active")
        with self.assertRaises(ValidationError):
            StaffProfile.objects.create(school=self.school_a, staff_id="A2", first_name="Beta",
                                        last_name="Two", gender="female", phone="0712345678", status="active")
        # A new school with no subscription keeps its legacy access.
        SchoolBranch.objects.create(school=self.school_b, name="South", code="M", is_active=True)

    @override_settings(SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=False)
    def test_rollout_is_off_by_default_and_existing_access_remains(self):
        SchoolSubscription.objects.create(school=self.school_a, plan=self.starter, status="active",
                                          starts_on=date(2026, 1, 1), ends_on=date(2027, 1, 1))
        self.client.force_login(self.admin_a)
        self.assertNotEqual(self.client.get(reverse("homework_list")).status_code, 403)
