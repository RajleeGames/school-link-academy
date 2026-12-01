"""Money formatting must never change transaction values or class/score inputs."""

from decimal import Decimal

from django.test import TestCase

from exams.forms import ExamResultForm
from fees.forms import FeeStructureForm, StudentInvoiceItemForm
from payroll.forms import SalaryStructureForm
from schools.forms import PlatformPlanForm, PlatformSubscriptionPaymentForm
from schools.money import normalize_grouped_money
from schools.models import SubscriptionPlan
from staff.forms import StaffProfileForm


class GroupedMoneyFormTests(TestCase):
    def test_server_accepts_correct_commas_without_changing_value(self):
        form = StudentInvoiceItemForm(data={"amount": "1,250,000.50"})
        self.assertEqual(form.data["amount"], "1250000.50")
        self.assertEqual(form.fields["amount"].clean(form.data["amount"]), Decimal("1250000.50"))
        self.assertEqual(form.fields["amount"].widget.input_type, "text")
        self.assertEqual(form.fields["amount"].widget.attrs["data-money-input"], "true")

    def test_invalid_comma_placement_is_not_silently_changed(self):
        self.assertEqual(normalize_grouped_money("12,34"), "12,34")
        self.assertEqual(normalize_grouped_money("1,23,456"), "1,23,456")
        form = StudentInvoiceItemForm(data={"amount": "12,34"})
        self.assertEqual(form.data["amount"], "12,34")
        with self.assertRaisesMessage(Exception, "Enter a number"):
            form.fields["amount"].clean(form.data["amount"])

    def test_finance_payroll_and_platform_money_fields_are_grouped(self):
        for form, names in (
            (FeeStructureForm(), ("amount",)),
            (SalaryStructureForm(), ("basic_salary", "housing_allowance", "tax_deduction")),
            (StaffProfileForm(), ("salary",)),
            (PlatformPlanForm(), ("monthly_price",)),
            (PlatformSubscriptionPaymentForm(), ("amount",)),
        ):
            for name in names:
                with self.subTest(form=form.__class__.__name__, field=name):
                    self.assertEqual(form.fields[name].widget.input_type, "text")
                    self.assertEqual(form.fields[name].widget.attrs.get("data-money-input"), "true")

    def test_marks_are_not_treated_as_currency(self):
        form = ExamResultForm()
        self.assertNotIn("data-money-input", form.fields["marks"].widget.attrs)

    def test_grouped_price_is_saved_as_exact_decimal(self):
        form = PlatformPlanForm(data={
            "code": "large_school", "name": "Large School",
            "description": "Test plan", "monthly_price": "1,250,000.50",
            "student_limit": "1000", "staff_limit": "100", "branch_limit": "2",
            "is_active": "on",
        })
        self.assertTrue(form.is_valid(), form.errors.as_text())
        saved = form.save()
        self.assertEqual(SubscriptionPlan.objects.get(pk=saved.pk).monthly_price, Decimal("1250000.50"))

