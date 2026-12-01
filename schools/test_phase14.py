"""Phase 14: assignment activates school-local module, URL, and quota limits."""

from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SchoolMembership
from academics.models import ClassLevel
from schools.models import SchoolProfile, SchoolSubscription, SubscriptionPlan
from schools.platform_services import feature_enabled
from students.models import ParentGuardian, Student


@override_settings(
    SCHOOLLINK_MULTI_SCHOOL_ENABLED=True,
    SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED=False,
    SCHOOLLINK_SUBSCRIPTION_ENFORCEMENT_ENABLED=False,
)
class PerSchoolPlanEnforcementTests(TestCase):
    def setUp(self):
        self.school_a = SchoolProfile.objects.create(name="River School")
        self.school_b = SchoolProfile.objects.create(name="Hill School")
        self.admin_a = User.objects.create_user("river_admin", password="Strong-Pass123!")
        self.admin_b = User.objects.create_user("hill_admin", password="Strong-Pass123!")
        SchoolMembership.objects.create(school=self.school_a, user=self.admin_a, role="admin")
        SchoolMembership.objects.create(school=self.school_b, user=self.admin_b, role="admin")
        self.owner = User.objects.create_superuser("platform_owner", "owner@example.com", "Strong-Pass123!")
        call_command("seed_schoollink_plans", apply=True, stdout=StringIO())

    def assign(self, school, code="starter", *, status="active"):
        self.client.force_login(self.owner)
        plan = SubscriptionPlan.objects.get(code=code)
        response = self.client.post(reverse("platform_subscription_create", args=[school.pk]), {
            "plan": plan.pk,
            "billing_cycle": "annual",
            "status": status,
            "starts_on": timezone.localdate().isoformat(),
            "ends_on": "",
            "grace_days": "7",
            "notes": "Test subscription",
        })
        self.assertEqual(response.status_code, 302)
        return SchoolSubscription.objects.get(school=school)

    def test_new_assignment_enforces_starter_on_sidebar_and_direct_links(self):
        contract = self.assign(self.school_a)
        self.assertTrue(contract.enforce_plan_features)
        self.assertEqual(contract.quoted_amount, Decimal("490000.00"))
        self.client.force_login(self.admin_a)

        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertNotContains(dashboard, 'href="/homework/list/"')

        denied = self.client.get(reverse("homework_list"))
        self.assertEqual(denied.status_code, 403)
        self.assertContains(denied, "ERROR 403", status_code=403)
        self.assertContains(denied, "Feature unavailable on this plan", status_code=403)
        self.assertEqual(self.client.post(reverse("homework_create"), {}).status_code, 403)
        self.assertEqual(self.client.get(reverse("parent_homework")).status_code, 403)
        self.assertEqual(self.client.get(reverse("student_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("school_subscription_status")).status_code, 200)

    def test_each_school_gets_only_its_own_plan_and_membership(self):
        self.assign(self.school_a, "starter")
        self.assign(self.school_b, "professional")
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("library_home")).status_code, 403)
        self.assertFalse(feature_enabled(self.school_a, "library"))
        self.assertEqual(self.client.post(reverse("school_select"), {"school_id": self.school_b.pk}).status_code, 404)

        self.client.force_login(self.admin_b)
        self.assertEqual(self.client.get(reverse("library_home")).status_code, 200)
        self.assertTrue(feature_enabled(self.school_b, "library"))
        self.assertEqual(self.client.get(reverse("payroll_home")).status_code, 403)

    def test_existing_contract_is_safe_until_explicitly_activated(self):
        plan = SubscriptionPlan.objects.get(code="starter")
        legacy = SchoolSubscription.objects.create(
            school=self.school_a, plan=plan, status="active",
            starts_on=timezone.localdate(), ends_on=timezone.localdate() + timedelta(days=29),
        )
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("homework_list")).status_code, 200)

        self.client.force_login(self.owner)
        endpoint = reverse("platform_subscription_enforcement", args=[self.school_a.pk])
        self.assertEqual(self.client.post(endpoint, {"action": "enable"}).status_code, 302)
        legacy.refresh_from_db()
        self.assertTrue(legacy.enforce_plan_features)
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("homework_list")).status_code, 403)

        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(endpoint, {"action": "disable"}).status_code, 302)
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("homework_list")).status_code, 200)

    def test_locked_excel_export_returns_error_but_basic_report_stays_open(self):
        self.assign(self.school_a, "starter")
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("student_report")).status_code, 200)
        self.assertEqual(self.client.get(reverse("export_student_report_excel")).status_code, 403)

        enterprise = SubscriptionPlan.objects.get(code="enterprise")
        SchoolSubscription.objects.create(
            school=self.school_b, plan=enterprise, status="active", enforce_plan_features=True,
            starts_on=timezone.localdate(), ends_on=timezone.localdate() + timedelta(days=29),
            quoted_amount=Decimal("1250000"),
        )
        self.client.force_login(self.admin_b)
        self.assertEqual(self.client.get(reverse("export_student_report_excel")).status_code, 200)

    def test_expired_enforced_subscription_preserves_read_only_access(self):
        plan = SubscriptionPlan.objects.get(code="starter")
        SchoolSubscription.objects.create(
            school=self.school_a, plan=plan, status="expired", enforce_plan_features=True,
            starts_on=timezone.localdate() - timedelta(days=45),
            ends_on=timezone.localdate() - timedelta(days=15), grace_days=7,
        )
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("student_list")).status_code, 200)
        denial = self.client.post(reverse("school_profile"), {})
        self.assertEqual(denial.status_code, 403)
        self.assertContains(denial, "Subscription renewal required", status_code=403)

    def test_legacy_school_without_contract_remains_usable(self):
        self.client.force_login(self.admin_b)
        self.assertEqual(self.client.get(reverse("homework_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("library_home")).status_code, 200)

    def test_student_capacity_is_enforced_even_on_direct_model_saves(self):
        subscription = self.assign(self.school_a)
        plan = subscription.plan
        plan.student_limit = 1
        plan.save(update_fields=["student_limit"])
        level = ClassLevel.objects.create(school=self.school_a, name="Form One")
        parent = ParentGuardian.objects.create(school=self.school_a, full_name="Guardian", phone="0712345678")
        Student.objects.create(
            school=self.school_a, first_name="First", last_name="Pupil",
            admission_number="RIV-1", gender="male", class_level=level,
            parent_guardian=parent, status="active",
        )
        with self.assertRaises(ValidationError):
            Student.objects.create(
                school=self.school_a, first_name="Second", last_name="Pupil",
                admission_number="RIV-2", gender="female", class_level=level,
                parent_guardian=parent, status="active",
            )
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.post(reverse("student_create"), {"status": "active"}).status_code, 403)
        self.assertEqual(Student.all_objects.filter(school=self.school_a).count(), 1)

    def test_only_platform_owner_can_toggle_restrictions_via_post(self):
        self.assign(self.school_a)
        url = reverse("platform_subscription_enforcement", args=[self.school_a.pk])
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.post(url, {"action": "disable"}).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {"action": "invalid"}).status_code, 403)
        self.assertTrue(SchoolSubscription.objects.get(school=self.school_a).enforce_plan_features)
