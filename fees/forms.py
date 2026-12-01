from django import forms
from academics.models import AcademicYear, ClassLevel, Term
from schools.form_mixins import TenantModelForm
from .models import StudentInvoiceItem
from .models import (
    FeeCategory,
    FeeStructure,
    StudentInvoice,
    StudentInvoiceItem,
    FeePayment,
)


class FeeCategoryForm(TenantModelForm):
    class Meta:
        model = FeeCategory
        fields = ["name", "description", "is_active"]

        widgets = {
            "name": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Example: Tuition Fee",
            }),
            "description": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 2,
            }),
            "is_active": forms.CheckboxInput(attrs={
                "class": "form-check-input",
            }),
        }


class InvoiceBatchForm(forms.Form):
    """Explicit school-scoped selection for safe class-wide fee invoicing."""

    class_level = forms.ModelChoiceField(queryset=ClassLevel.objects.none(),
        widget=forms.Select(attrs={"class": "form-select sl-search-select"}), label="Class")
    academic_year = forms.ModelChoiceField(queryset=AcademicYear.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}), label="Academic year")
    term = forms.ModelChoiceField(queryset=Term.objects.none(), required=False,
        widget=forms.Select(attrs={"class": "form-select"}), label="Term / semester")
    due_date = forms.DateField(required=True, label="Payment due date",
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}))
    confirm = forms.BooleanField(label="Generate invoices only for students without a bill for this year and term",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))

    def __init__(self, *args, school=None, **kwargs):
        super().__init__(*args, **kwargs)
        if school is None:
            return
        self.fields["class_level"].queryset = ClassLevel.objects.filter(school=school, is_active=True)
        self.fields["academic_year"].queryset = AcademicYear.objects.filter(school=school)
        self.fields["term"].queryset = Term.objects.filter(school=school).select_related("academic_year")

    def clean(self):
        values = super().clean()
        year, term = values.get("academic_year"), values.get("term")
        if term and year and term.academic_year_id != year.pk:
            self.add_error("term", "This term does not belong to the selected academic year.")
        return values


class FeeStructureForm(TenantModelForm):
    class Meta:
        model = FeeStructure
        fields = [
            "category",
            "academic_year",
            "term",
            "class_level",
            "amount",
            "is_required",
            "is_active",
        ]

        widgets = {
            "category": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search fee category...",
            }),
            "academic_year": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search academic year...",
            }),
            "term": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search term...",
            }),
            "class_level": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search class...",
            }),
            "amount": forms.NumberInput(attrs={
                "class": "form-control",
                "step": "0.01",
            }),
            "is_required": forms.CheckboxInput(attrs={
                "class": "form-check-input",
            }),
            "is_active": forms.CheckboxInput(attrs={
                "class": "form-check-input",
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "category" in self.fields:
            self.fields["category"].empty_label = "Search / select fee category"

        if "academic_year" in self.fields:
            self.fields["academic_year"].empty_label = "Search / select academic year"

        if "term" in self.fields:
            self.fields["term"].empty_label = "Search / select term"

        if "class_level" in self.fields:
            self.fields["class_level"].empty_label = "Search / select class"

    def clean(self):
        values = super().clean()
        term, year = values.get("term"), values.get("academic_year")
        if term and year and term.academic_year_id != year.pk:
            self.add_error("term", "This term belongs to another academic year.")
        return values


class StudentInvoiceForm(TenantModelForm):
    class Meta:
        model = StudentInvoice
        fields = [
            "student",
            "academic_year",
            "term",
            "invoice_number",
            "total_amount",
            "discount_amount",
            "invoice_date",
            "due_date",
            "notes",
        ]

        widgets = {
            "student": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search student by name or admission number...",
            }),
            "academic_year": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search academic year...",
            }),
            "term": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search term...",
            }),
            "invoice_number": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Example: INV-0001",
            }),
            "total_amount": forms.NumberInput(attrs={
                "class": "form-control",
                "step": "0.01",
            }),
            "discount_amount": forms.NumberInput(attrs={
                "class": "form-control",
                "step": "0.01",
            }),
            "invoice_date": forms.DateInput(attrs={
                "class": "form-control",
                "type": "date",
            }),
            "due_date": forms.DateInput(attrs={
                "class": "form-control",
                "type": "date",
            }),
            "notes": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 2,
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "student" in self.fields:
            self.fields["student"].empty_label = "Search / select student"

        if "academic_year" in self.fields:
            self.fields["academic_year"].empty_label = "Search / select academic year"

        if "term" in self.fields:
            self.fields["term"].empty_label = "Search / select term"

    def clean(self):
        values = super().clean()
        term, year = values.get("term"), values.get("academic_year")
        if term and year and term.academic_year_id != year.pk:
            self.add_error("term", "This term belongs to another academic year.")
        if values.get("discount_amount") is not None and values["discount_amount"] < 0:
            self.add_error("discount_amount", "Discount cannot be negative.")
        if self.instance and self.instance.pk and self.instance.payments.exists():
            for field in ("student", "academic_year", "term"):
                new_value = values.get(field)
                old_id = getattr(self.instance, f"{field}_id")
                if field in values and (new_value.pk if new_value else None) != old_id:
                    self.add_error(field, "Cannot change this field after a payment was recorded.")
        return values


class StudentInvoiceItemForm(TenantModelForm):
    class Meta:
        model = StudentInvoiceItem
        fields = ["category", "description", "amount"]

        widgets = {
            "category": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search fee category...",
            }),
            "description": forms.TextInput(attrs={
                "class": "form-control",
            }),
            "amount": forms.NumberInput(attrs={
                "class": "form-control",
                "step": "0.01",
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "category" in self.fields:
            self.fields["category"].empty_label = "Search / select fee category"


class FeePaymentForm(TenantModelForm):
    class Meta:
        model = FeePayment
        fields = [
            "invoice",
            "fee_item",
            "receipt_number",
            "payment_date",
            "amount",
            "method",
            "reference",
            "status",
            "received_by",
            "notes",
        ]

        widgets = {
            "invoice": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search invoice by student, number, or balance...",
            }),
            "fee_item": forms.Select(attrs={
                "class": "form-select",
            }),
            "receipt_number": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Example: REC-0001",
            }),
            "payment_date": forms.DateInput(attrs={
                "class": "form-control",
                "type": "date",
            }),
            "amount": forms.NumberInput(attrs={
                "class": "form-control",
                "step": "0.01",
            }),
            "method": forms.Select(attrs={
                "class": "form-select",
            }),
            "reference": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Transaction reference",
            }),
            "status": forms.Select(attrs={
                "class": "form-select",
            }),
            "received_by": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Receiver name",
            }),
            "notes": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 2,
            }),
        }

    def __init__(self, *args, **kwargs):
        invoice = kwargs.pop("invoice", None)
        super().__init__(*args, **kwargs)

        if "invoice" in self.fields:
            self.fields["invoice"].empty_label = "Search / select invoice"

        self.fields["fee_item"].required = False
        self.fields["fee_item"].empty_label = "General payment / choose fee item"

        if invoice:
            self.fields["fee_item"].queryset = StudentInvoiceItem.objects.filter(
                invoice=invoice
            ).select_related("category").order_by("category__name")
        elif self.instance and self.instance.pk and self.instance.invoice_id:
            self.fields["fee_item"].queryset = StudentInvoiceItem.objects.filter(
                invoice=self.instance.invoice
            ).select_related("category").order_by("category__name")
        else:
            self.fields["fee_item"].queryset = StudentInvoiceItem.objects.none()

    def clean(self):
        cleaned_data = super().clean()

        invoice = cleaned_data.get("invoice")
        fee_item = cleaned_data.get("fee_item")
        amount = cleaned_data.get("amount")
        status = cleaned_data.get("status")

        if invoice and fee_item and fee_item.invoice_id != invoice.id:
            raise forms.ValidationError(
                "Selected fee item does not belong to the selected invoice."
            )

        if invoice and invoice.status == "cancelled" and status != "cancelled":
            self.add_error("invoice", "Cancelled invoices cannot receive payments.")

        if amount is not None and amount <= 0:
            self.add_error("amount", "Payment must be greater than zero.")

        if invoice and amount is not None and amount > 0 and status != "cancelled":
            # Include the current confirmed payment when editing it so users
            # may correct it without receiving a false overpayment error.
            available = invoice.balance
            old = self.instance if self.instance and self.instance.pk else None
            if old and old.invoice_id == invoice.pk and old.status == "confirmed":
                available += old.amount
            if amount > available:
                self.add_error("amount", f"Amount exceeds the invoice's available balance (TZS {available:,.0f}).")
            if fee_item:
                from .utils import get_fee_item_balance
                item_available = get_fee_item_balance(
                    fee_item, exclude_payment=old if old and old.fee_item_id == fee_item.pk else None,
                )
                if amount > item_available:
                    self.add_error("amount", f"Amount exceeds the fee item's available balance (TZS {item_available:,.0f}).")

        receipt = cleaned_data.get("receipt_number")
        if receipt:
            duplicate = FeePayment.objects.filter(receipt_number__iexact=receipt)
            if self.instance and self.instance.pk:
                duplicate = duplicate.exclude(pk=self.instance.pk)
            if duplicate.exists():
                self.add_error("receipt_number", "This receipt number already exists for this school.")

        return cleaned_data
