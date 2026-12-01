"""Phase 17 end-to-end onboarding, guardian privacy and class fee billing."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SchoolMembership
from academics.models import AcademicYear, ClassLevel, Term
from fees.models import FeeCategory, FeePayment, FeeStructure, StudentInvoice
from schools.models import (SchoolApplication, SchoolBranch, SchoolProfile,
                            SchoolSubscription, SubscriptionPlan, SystemSetting)
from students.models import ParentGuardian, Student


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class SchoolLaunchFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("phase17_owner", "owner@test.example", "VeryStrongPassword!123")
        cls.plan = SubscriptionPlan.objects.create(
            code="phase17", name="School Starter", monthly_price=Decimal("49000.00"),
            student_limit=250,
        )

    def test_application_approval_creates_school_admin_and_selected_trial_atomically(self):
        application = SchoolApplication.objects.create(
            school_name="Village School", school_type="primary", school_mode="day",
            school_email="village@test.example", contact_name="Jane Parent",
            contact_email="jane@test.example", contact_phone="0712345678",
            requested_username="village_admin",
        )
        self.client.force_login(self.owner)
        response = self.client.post(reverse("platform_application_review", args=[application.pk]), {
            "action": "approve", "admin_password": "VeryStrongPassword!123",
            "trial_plan": self.plan.pk, "trial_days": 21, "review_note": "Verified documents",
        })
        self.assertEqual(response.status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, "approved")
        school = application.linked_school
        self.assertIsNotNone(school)
        self.assertEqual(school.phone, "0712345678")
        admin = User.objects.get(username="village_admin")
        self.assertEqual(admin.first_name, "Jane Parent")
        self.assertTrue(admin.check_password("VeryStrongPassword!123"))
        self.assertTrue(admin.account_profile.must_change_password)
        self.assertTrue(SchoolMembership.objects.filter(school=school, user=admin, role="admin").exists())
        self.assertTrue(SchoolBranch.objects.filter(school=school, code="MAIN").exists())
        self.assertTrue(SystemSetting.objects.filter(school=school).exists())
        trial = SchoolSubscription.objects.get(school=school)
        self.assertEqual(trial.plan, self.plan)
        self.assertTrue(trial.enforce_plan_features)
        self.assertEqual((trial.ends_on - trial.starts_on).days, 20)
        self.client.post(reverse("platform_application_review", args=[application.pk]), {
            "action": "approve", "admin_password": "VeryStrongPassword!123",
        })
        self.assertEqual(SchoolProfile.objects.filter(name="Village School").count(), 1)

    def test_manual_school_creation_with_optional_trial(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse("platform_create_school"), {
            "school_name": "Another Academy", "school_short_name": "AA", "school_type": "secondary",
            "school_mode": "boarding", "school_email": "another@test.example",
            "admin_username": "another_admin", "admin_email": "admin@test.example",
            "admin_password": "VeryStrongPassword!123", "trial_plan": self.plan.pk, "trial_days": 14,
        })
        school = SchoolProfile.objects.get(name="Another Academy")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SchoolSubscription.objects.get(school=school).status, "trial")

    def test_school_setup_checklist_only_shows_current_school(self):
        school_a = SchoolProfile.objects.create(name="Onboarding A")
        school_b = SchoolProfile.objects.create(name="Onboarding B")
        admin = User.objects.create_user("onboarding_admin", password="VeryStrongPassword!123")
        SchoolMembership.objects.create(school=school_a, user=admin, role="admin")
        AcademicYear.objects.create(school=school_b, name="2026", start_date=timezone.localdate(),
                                    end_date=timezone.localdate() + timedelta(days=365))
        self.client.force_login(admin)
        response = self.client.get(reverse("school_getting_started"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Onboarding A")
        self.assertEqual(response.context["completed"], 0)
        self.assertEqual(response.context["total"], 8)
        self.assertNotContains(response, "Onboarding B")


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class GuardianAndBillingFlowTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="Brook School", email="brook@test.example")
        self.other_school = SchoolProfile.objects.create(name="Foreign School")
        self.admin = User.objects.create_user("brook_admin", password="VeryStrongPassword!123")
        self.other_admin = User.objects.create_user("foreign_admin", password="VeryStrongPassword!123")
        self.guardian_user = User.objects.create_user("guardian_one", password="VeryStrongPassword!123")
        self.new_guardian_user = User.objects.create_user("guardian_two", password="VeryStrongPassword!123")
        for school, user, role in (
            (self.school, self.admin, "admin"), (self.other_school, self.other_admin, "admin"),
            (self.school, self.guardian_user, "parent"), (self.school, self.new_guardian_user, "parent"),
        ):
            SchoolMembership.objects.create(school=school, user=user, role=role)
        self.parent = ParentGuardian.objects.create(
            school=self.school, full_name="Old Parent", relationship="mother",
            phone="0712111111", user=self.guardian_user,
        )
        self.new_parent = ParentGuardian.objects.create(
            school=self.school, full_name="New Parent", relationship="father",
            phone="0712222222", user=self.new_guardian_user,
        )
        self.other_parent = ParentGuardian.objects.create(
            school=self.other_school, full_name="Foreign Parent", phone="0712333333",
        )
        self.year = AcademicYear.objects.create(
            school=self.school, name="2026", start_date=timezone.localdate(),
            end_date=timezone.localdate() + timedelta(days=300), is_current=True,
        )
        self.other_year = AcademicYear.objects.create(
            school=self.other_school, name="2026", start_date=timezone.localdate(),
            end_date=timezone.localdate() + timedelta(days=300),
        )
        self.term = Term.objects.create(
            school=self.school, academic_year=self.year, name="term_1",
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=100),
        )
        self.cls = ClassLevel.objects.create(school=self.school, name="Standard Six", order=6)
        self.foreign_class = ClassLevel.objects.create(school=self.other_school, name="Standard Seven")
        self.students = []
        for i in range(3):
            self.students.append(Student.objects.create(
                school=self.school, admission_number=f"SL-{i}", first_name=f"Child{i}",
                last_name="Family", gender="male", class_level=self.cls,
                parent_guardian=self.parent, status="active",
            ))
        self.inactive = Student.objects.create(
            school=self.school, admission_number="SL-INACTIVE", first_name="Inactive",
            last_name="Child", gender="male", class_level=self.cls,
            parent_guardian=self.parent, status="inactive",
        )
        self.foreign_student = Student.objects.create(
            school=self.other_school, admission_number="FOREIGN", first_name="Foreign",
            last_name="Child", gender="female", class_level=self.foreign_class,
            parent_guardian=self.other_parent,
        )
        self.tuition = FeeCategory.objects.create(school=self.school, name="Tuition")
        self.books = FeeCategory.objects.create(school=self.school, name="Books")
        FeeStructure.objects.create(school=self.school, category=self.tuition, academic_year=self.year,
                                    class_level=self.cls, amount=Decimal("100000"))
        FeeStructure.objects.create(school=self.school, category=self.tuition, academic_year=self.year,
                                    term=self.term, class_level=self.cls, amount=Decimal("80000"))
        FeeStructure.objects.create(school=self.school, category=self.books, academic_year=self.year,
                                    term=self.term, class_level=self.cls, amount=Decimal("20000"))

    def billing_data(self, **overrides):
        data = {"class_level": self.cls.pk, "academic_year": self.year.pk,
                "term": self.term.pk, "due_date": str(timezone.localdate() + timedelta(days=20)),
                "confirm": "on"}
        data.update(overrides)
        return data

    def test_guardian_link_requires_confirmation_and_removes_old_access(self):
        student = self.students[0]
        self.client.force_login(self.admin)
        url = reverse("parent_students_manage", args=[self.new_parent.pk])
        page = self.client.get(url)
        self.assertContains(page, "New Parent")
        self.assertEqual(self.client.post(url, {"student": student.pk}).status_code, 200)
        student.refresh_from_db()
        self.assertEqual(student.parent_guardian, self.parent)
        self.assertEqual(self.client.post(url, {
            "student": student.pk, "confirm_reassignment": "on",
        }).status_code, 302)
        student.refresh_from_db()
        self.assertEqual(student.parent_guardian, self.new_parent)
        self.client.force_login(self.guardian_user)
        self.assertEqual(self.client.get(reverse("parent_student_invoices", args=[student.pk])).status_code, 404)
        self.client.force_login(self.new_guardian_user)
        self.assertEqual(self.client.get(reverse("parent_student_invoices", args=[student.pk])).status_code, 200)

    def test_cross_school_guardian_and_student_cannot_be_linked(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("parent_students_manage", args=[self.other_parent.pk])).status_code, 404)
        response = self.client.post(reverse("parent_students_manage", args=[self.new_parent.pk]), {
            "student": self.foreign_student.pk, "confirm_reassignment": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.foreign_student.refresh_from_db()
        self.assertEqual(self.foreign_student.parent_guardian, self.other_parent)

    def test_new_parent_login_is_linked_to_school_and_requires_phone_activation(self):
        parent = ParentGuardian.objects.create(
            school=self.school, full_name="Invited Mother", phone="0713444555",
        )
        self.client.force_login(self.admin)
        response = self.client.post(reverse("create_parent_login", args=[parent.pk]), {
            "confirm_phone": "on",
        })
        self.assertEqual(response.status_code, 302)
        parent.refresh_from_db()
        self.assertIsNotNone(parent.user_id)
        self.assertFalse(parent.user.has_usable_password())
        self.assertFalse(parent.user.account_profile.must_change_password)
        self.assertEqual(parent.user.account_profile.phone, "+255713444555")
        self.assertTrue(SchoolMembership.objects.filter(
            user=parent.user, school=self.school, role="parent", is_active=True,
        ).exists())
        self.assertFalse(SchoolMembership.objects.filter(user=parent.user, school=self.other_school).exists())
        self.client.force_login(self.other_admin)
        self.assertEqual(self.client.post(reverse("create_parent_login", args=[parent.pk]), {
            "confirm_phone": "on",
        }).status_code, 404)

    def test_parent_register_paginates_but_filters_only_current_school(self):
        for index in range(32):
            ParentGuardian.objects.create(school=self.school, full_name=f"Sample Parent {index:02d}",
                                          phone=f"07123{index:05d}")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("parent_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["parents"].paginator.count, 34)
        self.assertEqual(len(response.context["parents"]), 30)
        self.assertNotContains(response, "Foreign Parent")
        searched = self.client.get(reverse("parent_list") + "?q=Sample+Parent+31")
        self.assertEqual(searched.context["parents"].paginator.count, 1)

    def test_batch_bills_active_students_once_and_prefers_term_amount(self):
        self.client.force_login(self.admin)
        url = reverse("invoice_batch_create")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(StudentInvoice.objects.count(), 0)
        response = self.client.post(url, self.billing_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(StudentInvoice.objects.count(), 3)
        for invoice in StudentInvoice.objects.all():
            self.assertEqual(invoice.total_amount, Decimal("100000.00"))
            self.assertEqual(invoice.items.count(), 2)
            self.assertEqual(invoice.items.get(category=self.tuition).amount, Decimal("80000"))
        first_invoice = StudentInvoice.objects.filter(student=self.students[0]).first()
        first_invoice.discount_amount = Decimal("15000")
        first_invoice.save(update_fields=["discount_amount"])
        response = self.client.post(url, self.billing_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(StudentInvoice.objects.count(), 3)
        first_invoice.refresh_from_db()
        self.assertEqual(first_invoice.discount_amount, Decimal("15000"))
        self.assertFalse(StudentInvoice.objects.filter(student=self.inactive).exists())

    def test_large_class_is_processed_in_safe_repeatable_batches(self):
        for index in range(3, 253):
            Student.objects.create(school=self.school, admission_number=f"SL-{index}",
                                   first_name=f"Child{index}", last_name="Family", gender="male",
                                   class_level=self.cls, parent_guardian=self.parent)
        self.client.force_login(self.admin)
        url = reverse("invoice_batch_create")
        self.assertEqual(self.client.post(url, self.billing_data()).status_code, 302)
        self.assertEqual(StudentInvoice.objects.count(), 250)
        self.assertEqual(self.client.post(url, self.billing_data()).status_code, 302)
        self.assertEqual(StudentInvoice.objects.count(), 253)
        self.assertEqual(self.client.post(url, self.billing_data()).status_code, 302)
        self.assertEqual(StudentInvoice.objects.count(), 253)
        invoices = self.client.get(reverse("invoice_list"))
        self.assertEqual(len(invoices.context["invoices"]), 50)
        self.assertEqual(invoices.context["invoices"].paginator.count, 253)

    def test_invalid_school_and_year_term_are_rejected_before_writing(self):
        self.client.force_login(self.admin)
        url = reverse("invoice_batch_create")
        for data in (self.billing_data(class_level=self.foreign_class.pk),
                     self.billing_data(academic_year=self.other_year.pk)):
            response = self.client.post(url, data)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
        self.assertFalse(StudentInvoice.objects.exists())

    def test_new_class_billing_rejects_unmatched_year_term(self):
        second_year = AcademicYear.objects.create(
            school=self.school, name="2027", start_date=timezone.localdate() + timedelta(days=350),
            end_date=timezone.localdate() + timedelta(days=700),
        )
        self.client.force_login(self.admin)
        response = self.client.post(reverse("invoice_batch_create"), self.billing_data(academic_year=second_year.pk))
        self.assertEqual(response.status_code, 200)
        self.assertIn("term", response.context["form"].errors)
        self.assertEqual(StudentInvoice.objects.count(), 0)

    def test_fee_overview_uses_discounted_balance_and_confirmed_payments(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("invoice_batch_create"), self.billing_data())
        inv = StudentInvoice.objects.filter(student=self.students[0]).first()
        inv.discount_amount = Decimal("15000")
        inv.save(update_fields=["discount_amount"])
        FeePayment.objects.create(school=self.school, invoice=inv, receipt_number="REC-P17",
                                  amount=Decimal("25000"), status="confirmed")
        page = self.client.get(reverse("fees_home"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["total_invoiced"], Decimal("285000"))
        self.assertEqual(page.context["total_paid"], Decimal("25000"))
        self.assertEqual(page.context["outstanding"], Decimal("260000"))
        self.assertEqual(page.context["total_students_with_debt"], 3)

    def test_payment_form_rejects_overpayment_and_cross_invoice_item(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("invoice_batch_create"), self.billing_data())
        invoice = StudentInvoice.objects.get(student=self.students[0])
        another = StudentInvoice.objects.get(student=self.students[1])
        FeePayment.objects.create(school=self.school, invoice=invoice, receipt_number="REC-ONE",
                                  amount=Decimal("95000"), status="confirmed")
        payload = {"invoice": invoice.pk, "receipt_number": "REC-TWO",
                   "payment_date": str(timezone.localdate()), "amount": "10000",
                   "status": "confirmed", "method": "cash"}
        response = self.client.post(reverse("payment_create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertEqual(FeePayment.objects.count(), 1)
        payload["amount"] = "5000"
        payload["fee_item"] = another.items.first().pk
        response = self.client.post(reverse("payment_create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FeePayment.objects.count(), 1)

    def test_excess_discount_rolls_back_new_invoice_and_paid_invoice_update(self):
        self.client.force_login(self.admin)
        invoice_data = {
            "student": self.students[0].pk, "academic_year": self.year.pk,
            "term": self.term.pk, "invoice_number": "MANUAL-17",
            "invoice_date": str(timezone.localdate()), "total_amount": "0",
            "discount_amount": "200000", "notes": "Too much discount",
        }
        response = self.client.post(reverse("invoice_create"), invoice_data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("discount_amount", response.context["form"].errors)
        self.assertFalse(StudentInvoice.objects.exists())

        self.client.post(reverse("invoice_batch_create"), self.billing_data())
        invoice = StudentInvoice.objects.get(student=self.students[0])
        FeePayment.objects.create(school=self.school, invoice=invoice,
                                  receipt_number="REC-PAID", amount=Decimal("70000"), status="confirmed")
        invoice_data.update({"invoice_number": invoice.invoice_number, "total_amount": "100000",
                             "discount_amount": "40000"})
        response = self.client.post(reverse("invoice_update", args=[invoice.pk]), invoice_data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("discount_amount", response.context["form"].errors)
        invoice.refresh_from_db()
        self.assertEqual(invoice.discount_amount, Decimal("0.00"))
        self.assertEqual(invoice.paid_amount, Decimal("70000"))
