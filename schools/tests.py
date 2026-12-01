import importlib
import inspect
import io
import tempfile
from unittest.mock import patch

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError, EmptyResultSet
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.contrib.auth.models import User
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from academics.forms import SubjectForm
from academics.models import ClassLevel, Subject
from accounts.models import SchoolMembership
from expenses.models import Expense, ExpenseCategory
from fees.forms import FeePaymentForm
from payroll.forms import SalaryStructureForm
from students.forms import StudentForm
from students.models import ParentGuardian, Student
from .tenancy import school_context

from .models import SchoolBranch, SchoolProfile, SchoolSubscription, SubscriptionPlan, SystemSetting


class TenantFoundationTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="Existing School")

    def test_new_branch_retains_school_link(self):
        branch = SchoolBranch.objects.create(school=self.school, name="Main", code="MAIN")
        self.assertEqual(branch.school_id, self.school.pk)

    def test_school_settings_keep_school_link(self):
        settings = SystemSetting.objects.create(school=self.school, receipt_prefix="SL")
        self.assertEqual(settings.school_id, self.school.pk)

    def test_subscription_catalog_does_not_auto_charge(self):
        from datetime import date

        plan = SubscriptionPlan.objects.create(code="starter", name="Starter", monthly_price=20000)
        sub = SchoolSubscription.objects.create(school=self.school, plan=plan, starts_on=date(2026, 11, 17))
        self.assertEqual(sub.status, "trial")
        self.assertEqual(sub.school, self.school)


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class TwoSchoolIsolationTests(TestCase):
    """Two schools can reuse business codes, but never view or link each other's rows."""

    def setUp(self):
        self.school_a = SchoolProfile.objects.create(name="Hillcrest Primary")
        self.school_b = SchoolProfile.objects.create(name="Valley Academy")
        self.user_a = User.objects.create_user("hillcrest_admin", password="Test-Pass-For-Hillcrest-123")
        self.user_b = User.objects.create_user("valley_admin", password="Test-Pass-For-Valley-123")
        SchoolMembership.objects.update_or_create(
            school=self.school_a, user=self.user_a,
            defaults={"role": "admin", "is_active": True},
        )
        SchoolMembership.objects.update_or_create(
            school=self.school_b, user=self.user_b,
            defaults={"role": "admin", "is_active": True},
        )
        with school_context(self.school_a.pk):
            self.class_a = ClassLevel.objects.create(name="Standard One", order=1)
            self.parent_a = ParentGuardian.objects.create(full_name="Hillcrest Parent", phone="0711000001")
            self.student_a = Student.objects.create(
                admission_number="STD-001", first_name="Hillcrest", last_name="Child",
                gender="female", class_level=self.class_a, parent_guardian=self.parent_a,
            )
        with school_context(self.school_b.pk):
            self.class_b = ClassLevel.objects.create(name="Standard One", order=1)
            self.parent_b = ParentGuardian.objects.create(full_name="Valley Parent", phone="0711000002")
            self.student_b = Student.objects.create(
                admission_number="STD-001", first_name="Valley", last_name="Child",
                gender="male", class_level=self.class_b, parent_guardian=self.parent_b,
            )

    def test_each_school_sees_only_its_students(self):
        with school_context(self.school_a.pk):
            self.assertEqual(list(Student.objects.values_list("pk", flat=True)), [self.student_a.pk])
            self.assertEqual(list(ClassLevel.objects.values_list("pk", flat=True)), [self.class_a.pk])
        with school_context(self.school_b.pk):
            self.assertEqual(list(Student.objects.values_list("pk", flat=True)), [self.student_b.pk])
            self.assertEqual(list(ClassLevel.objects.values_list("pk", flat=True)), [self.class_b.pk])

    def test_school_cannot_link_another_schools_parent_or_class(self):
        with school_context(self.school_a.pk):
            with self.assertRaises(PermissionDenied):
                Student.objects.create(
                    admission_number="STD-002", first_name="Cross", last_name="Linked",
                    gender="male", class_level=self.class_a, parent_guardian=self.parent_b,
                )
            with self.assertRaises(PermissionDenied):
                Student.objects.create(
                    admission_number="STD-003", first_name="Cross", last_name="Class",
                    gender="male", class_level=self.class_b, parent_guardian=self.parent_a,
                )

    def test_school_cannot_reassign_existing_record(self):
        with school_context(self.school_a.pk):
            own_student = Student.objects.get(pk=self.student_a.pk)
            own_student.school = self.school_b
            with self.assertRaises(PermissionDenied):
                own_student.save()

    def test_bulk_operations_cannot_bypass_school_ownership(self):
        with school_context(self.school_a.pk):
            with self.assertRaises(PermissionDenied):
                Student.objects.filter(pk=self.student_a.pk).update(school_id=self.school_b.pk)
            with self.assertRaises(PermissionDenied):
                Student.objects.filter(pk=self.student_a.pk).update(parent_guardian=self.parent_b)
            with self.assertRaises(PermissionDenied):
                Student.objects.bulk_create([
                    Student(
                        admission_number="BULK-1", first_name="Bulk", last_name="Unsafe",
                        gender="male", class_level=self.class_a, parent_guardian=self.parent_a,
                    )
                ])

    def test_old_school_people_are_rejected_by_new_school_dropdowns(self):
        with school_context(self.school_b.pk):
            fields = StudentForm().fields
            self.assertEqual(list(fields["parent_guardian"].queryset), [self.parent_b])
            self.assertEqual(list(fields["class_level"].queryset), [self.class_b])
            with self.assertRaises(ValidationError):
                fields["parent_guardian"].clean(self.parent_a.pk)
            with self.assertRaises(ValidationError):
                fields["class_level"].clean(self.class_a.pk)

    def test_all_operational_form_relationships_are_scoped(self):
        app_labels = (
            "academics", "students", "staff", "fees", "attendance", "exams",
            "expenses", "discipline", "homework", "hostel", "inventory", "library",
            "payroll", "timetable", "transport", "schools", "accounts",
        )
        checked = 0
        with school_context(self.school_b.pk):
            for app_label in app_labels:
                module = importlib.import_module(app_label + ".forms")
                for _, cls in inspect.getmembers(module, inspect.isclass):
                    if cls.__module__ != module.__name__ or not issubclass(cls, forms.BaseForm):
                        continue
                    instance = cls()
                    for field in instance.fields.values():
                        if not isinstance(field, (forms.ModelChoiceField, forms.ModelMultipleChoiceField)):
                            continue
                        if not any(p.name == "school" for p in field.queryset.model._meta.fields):
                            continue
                        checked += 1
                        try:
                            sql = str(field.queryset.query)
                        except EmptyResultSet:
                            continue  # An intentionally empty queryset cannot expose old records.
                        self.assertIn('"school_id"', sql.partition(" WHERE ")[2], msg=f"Unscoped: {cls.__name__}")
        self.assertGreaterEqual(checked, 69)

    def test_cross_school_many_to_many_is_rejected_even_outside_forms(self):
        with school_context(self.school_b.pk):
            forged_form = SubjectForm(data={
                "name": "Geography", "code": "GEO", "subject_type": "compulsory",
                "class_levels": [str(self.class_a.pk)], "is_active": "on",
            })
            self.assertFalse(forged_form.is_valid())
            subject = Subject.objects.create(name="Science", code="SCI")
            subject.class_levels.add(self.class_b)
            with self.assertRaises(PermissionDenied):
                with transaction.atomic():
                    subject.class_levels.add(self.class_a)
            with self.assertRaises(PermissionDenied):
                with transaction.atomic():
                    self.class_a.subjects.add(subject)
            through = Subject.class_levels.through
            self.assertFalse(through.objects.filter(subject_id=subject.pk, classlevel_id=self.class_a.pk).exists())

    def test_read_only_isolation_audit_detects_existing_bad_links(self):
        with school_context(self.school_b.pk):
            subject = Subject.objects.create(name="Audit Subject", code="AUD")
        Subject.class_levels.through.objects.create(subject_id=subject.pk, classlevel_id=self.class_a.pk)
        output = io.StringIO()
        call_command("audit_school_isolation", stdout=output)
        self.assertIn("CROSS-SCHOOL M2M academics.Subject.class_levels: 1", output.getvalue())
        self.assertIn("No data changed", output.getvalue())

    def test_isolation_audit_fails_clearly_when_schema_is_not_migrated(self):
        existing = connection.introspection.table_names()
        old_schema = [name for name in existing if name != Student._meta.db_table]
        with patch.object(connection.introspection, "table_names", return_value=old_schema):
            with self.assertRaisesMessage(CommandError, "missing database tables"):
                call_command("audit_school_isolation", strict=True)

    def test_private_student_media_is_not_accessible_from_other_school(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            name = default_storage.save("students/photos/test-tenant-photo.txt", ContentFile(b"private test photo"))
            with school_context(self.school_a.pk):
                self.student_a.photo.name = name
                self.student_a.save(update_fields=["photo"])
            url = reverse("school_media", kwargs={"asset_path": name})
            self.client.force_login(self.user_a)
            session = self.client.session
            session["schoollink_school_id"] = self.school_a.pk
            session.save()
            own_response = self.client.get(url)
            self.assertEqual(own_response.status_code, 200)
            own_response.close()
            self.client.force_login(self.user_b)
            session = self.client.session
            session["schoollink_school_id"] = self.school_b.pk
            session.save()
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_school_staff_cannot_enter_global_django_admin(self):
        self.user_a.is_staff = True
        self.user_a.save(update_fields=["is_staff"])
        self.client.force_login(self.user_a)
        self.assertEqual(self.client.get("/admin/").status_code, 403)
        self.assertEqual(self.client.get("/admin/auth/user/").status_code, 403)

        platform_admin = User.objects.create_superuser(
            "worldlink_platform_admin", "owner@example.test", "Strong-Platform-Password-123",
        )
        self.client.force_login(platform_admin)
        session = self.client.session
        session["schoollink_school_id"] = self.school_a.pk
        session.save()
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_uploaded_html_is_a_download_not_executable_same_origin_content(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            with school_context(self.school_a.pk):
                category = ExpenseCategory.objects.create(name="Operations")
                expense = Expense.objects.create(
                    category=category, expense_number="SECURITY-001",
                    title="Private expense attachment", amount=1000,
                    receipt_file=ContentFile(
                        b"<html><script>alert('untrusted upload')</script></html>",
                        name="untrusted-receipt.html",
                    ),
                )
            url = reverse("school_media", kwargs={"asset_path": expense.receipt_file.name})
            self.client.force_login(self.user_a)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/octet-stream")
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertEqual(response["Content-Security-Policy"], "sandbox")
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            response.close()
            self.client.force_login(self.user_b)
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_parent_cannot_open_another_childs_photo_in_same_school(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            parent_user = User.objects.create_user("test_parent", password="Parent-Password-123")
            SchoolMembership.objects.create(school=self.school_a, user=parent_user, role="parent")
            own_photo = default_storage.save("students/photos/child-own.txt", ContentFile(b"own"))
            other_photo = default_storage.save("students/photos/child-other.txt", ContentFile(b"other"))
            with school_context(self.school_a.pk):
                self.parent_a.user = parent_user
                self.parent_a.save(update_fields=["user"])
                self.student_a.photo.name = own_photo
                self.student_a.save(update_fields=["photo"])
                other_guardian = ParentGuardian.objects.create(full_name="Another Parent", phone="0711111199")
                Student.objects.create(
                    admission_number="OTHER-001", first_name="Another", last_name="Child",
                    gender="female", class_level=self.class_a, parent_guardian=other_guardian,
                    photo=other_photo,
                )
            self.client.force_login(parent_user)
            session = self.client.session
            session["schoollink_school_id"] = self.school_a.pk
            session.save()
            allowed = self.client.get(reverse("school_media", kwargs={"asset_path": own_photo}))
            self.assertEqual(allowed.status_code, 200)
            allowed.close()
            self.assertEqual(
                self.client.get(reverse("school_media", kwargs={"asset_path": other_photo})).status_code,
                404,
            )

    def test_other_school_is_not_in_school_switcher(self):
        self.client.force_login(self.user_a)
        response = self.client.get(reverse("school_select"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Hillcrest Primary")
        self.assertNotContains(response, "Valley Academy")
        response = self.client.post(reverse("school_select"), {"school_id": self.school_b.pk})
        self.assertEqual(response.status_code, 404)

    def test_platform_access_denied_to_school_admin(self):
        self.client.force_login(self.user_a)
        response = self.client.get(reverse("platform_dashboard"))
        self.assertEqual(response.status_code, 403)

    def test_disabling_one_school_membership_does_not_disable_other_school(self):
        shared_teacher = User.objects.create_user("shared_teacher", password="Shared-Teacher-Test-123")
        SchoolMembership.objects.create(school=self.school_a, user=shared_teacher, role="teacher")
        SchoolMembership.objects.create(school=self.school_b, user=shared_teacher, role="teacher")
        self.client.force_login(self.user_a)
        session = self.client.session
        session["schoollink_school_id"] = self.school_a.pk
        session.save()
        response = self.client.post(
            reverse("user_permission_update", args=[shared_teacher.pk]), {"is_active": ""},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(SchoolMembership.objects.get(school=self.school_a, user=shared_teacher).is_active)
        self.assertTrue(SchoolMembership.objects.get(school=self.school_b, user=shared_teacher).is_active)
        shared_teacher.refresh_from_db()
        self.assertTrue(shared_teacher.is_active)

    def test_platform_creates_second_school_with_admin_and_defaults(self):
        platform_owner = User.objects.create_superuser("worldlink_owner", "owner@example.com", "Platform-Test-Password-123")
        self.client.force_login(platform_owner)
        response = self.client.post(reverse("platform_create_school"), {
            "school_name": "Lake View Secondary",
            "school_short_name": "Lake View",
            "school_type": SchoolProfile.SCHOOL_TYPE_CHOICES[0][0],
            "school_mode": SchoolProfile.SCHOOL_MODE_CHOICES[0][0],
            "school_email": "school@example.com",
            "admin_username": "lake_admin", "admin_email": "admin@lake.example.com",
            "admin_password": "Unique-And-Strong-Password-987",
        })
        self.assertEqual(response.status_code, 302)
        new_school = SchoolProfile.objects.get(name="Lake View Secondary")
        new_admin = User.objects.get(username="lake_admin")
        self.assertTrue(SchoolMembership.objects.filter(school=new_school, user=new_admin, role="admin").exists())
        self.assertTrue(SystemSetting.objects.filter(school=new_school).exists())
        self.assertTrue(SchoolBranch.objects.filter(school=new_school, code="MAIN").exists())

    @override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=False)
    def test_safe_mode_prevents_locking_old_school_by_onboarding(self):
        platform_owner = User.objects.create_superuser("safe_owner", "safe@example.com", "Safe-Test-Password-123")
        self.client.force_login(platform_owner)
        response = self.client.get(reverse("platform_create_school"))
        self.assertRedirects(response, reverse("platform_dashboard"))

    def test_new_school_admin_must_change_initial_password(self):
        new_user = User.objects.create_user("temporary_admin", password="Original-Password-123")
        SchoolMembership.objects.create(school=self.school_a, user=new_user, role="admin")
        profile = new_user.account_profile
        profile.must_change_password = True
        profile.save(update_fields=["must_change_password"])
        self.client.force_login(new_user)
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(response, reverse("password_change"))
        response = self.client.post(reverse("password_change"), {
            "old_password": "Original-Password-123",
            "new_password1": "New-Temporary-Password-456",
            "new_password2": "New-Temporary-Password-456",
        })
        self.assertEqual(response.status_code, 302)
        profile.refresh_from_db()
        self.assertFalse(profile.must_change_password)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)


class LegacyDataMigrationTests(TransactionTestCase):
    """Proves that Phase 1 does not delete legacy records or change their IDs."""

    migrate_from = [("accounts", "0001_initial"), ("schools", "0002_schoolbranch_systemsetting")]
    migrate_to = [("accounts", "0003_backfill_memberships"), ("schools", "0004_backfill_legacy_school")]

    def setUp(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        old_school = old_apps.get_model("schools", "SchoolProfile")
        old_branch = old_apps.get_model("schools", "SchoolBranch")
        old_settings = old_apps.get_model("schools", "SystemSetting")
        old_user = old_apps.get_model("auth", "User")
        old_profile = old_apps.get_model("accounts", "UserProfile")

        school = old_school.objects.create(name="Original School")
        branch = old_branch.objects.create(name="Main Branch", code="MAIN")
        settings = old_settings.objects.create(receipt_prefix="OLD")
        user = old_user.objects.create(username="original_teacher", is_active=True)
        old_profile.objects.create(user_id=user.pk, role="teacher")
        self.record_ids = (school.pk, branch.pk, settings.pk, user.pk)

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        MigrationExecutor(connection).migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    def test_legacy_school_branch_settings_and_user_survive(self):
        school_pk, branch_pk, settings_pk, user_pk = self.record_ids
        School = self.apps.get_model("schools", "SchoolProfile")
        Branch = self.apps.get_model("schools", "SchoolBranch")
        Setting = self.apps.get_model("schools", "SystemSetting")
        Member = self.apps.get_model("accounts", "SchoolMembership")

        self.assertEqual(School.objects.get(pk=school_pk).name, "Original School")
        self.assertEqual(Branch.objects.get(pk=branch_pk).school_id, school_pk)
        self.assertEqual(Setting.objects.get(pk=settings_pk).school_id, school_pk)
        self.assertEqual(Member.objects.get(user_id=user_pk).school_id, school_pk)
        self.assertEqual(Member.objects.get(user_id=user_pk).role, "teacher")


class LegacyStudentMigrationTests(TransactionTestCase):
    """Prove a pre-tenancy student and guardian retain IDs after Phase 2 backfill."""

    migrate_from = [
        ("schools", "0002_schoolbranch_systemsetting"),
        ("academics", "0001_initial"),
        ("students", "0001_initial"),
    ]

    def setUp(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old = executor.loader.project_state(self.migrate_from).apps

        school = old.get_model("schools", "SchoolProfile").objects.create(name="Original Legacy School")
        class_level = old.get_model("academics", "ClassLevel").objects.create(name="Form One")
        guardian = old.get_model("students", "ParentGuardian").objects.create(
            full_name="Legacy Parent", phone="0712000001",
        )
        student = old.get_model("students", "Student").objects.create(
            admission_number="LEGACY-001", first_name="Legacy", last_name="Student",
            gender="female", class_level_id=class_level.pk, parent_guardian_id=guardian.pk,
        )
        self.ids = (school.pk, class_level.pk, guardian.pk, student.pk)

        executor = MigrationExecutor(connection)
        executor.migrate([("schools", "0006_backfill_operational_school_ownership")])
        self.migrated_apps = executor.loader.project_state(
            [("schools", "0006_backfill_operational_school_ownership")]
        ).apps

    def tearDown(self):
        MigrationExecutor(connection).migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    def test_student_guardian_and_class_survive_migration(self):
        school_pk, class_pk, parent_pk, student_pk = self.ids
        for app_label, model_name, pk in (
            ("academics", "ClassLevel", class_pk),
            ("students", "ParentGuardian", parent_pk),
            ("students", "Student", student_pk),
        ):
            model = self.migrated_apps.get_model(app_label, model_name)
            self.assertEqual(model.objects.get(pk=pk).school_id, school_pk)
        student = self.migrated_apps.get_model("students", "Student").objects.get(pk=student_pk)
        self.assertEqual(student.admission_number, "LEGACY-001")
        self.assertEqual(student.parent_guardian_id, parent_pk)
