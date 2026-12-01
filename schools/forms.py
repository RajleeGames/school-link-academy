from django import forms
from schools.form_mixins import TenantModelForm
from schools.money import GroupedMoneyModelFormMixin
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from schools.tenancy import current_school_id

from .models import (
    SchoolApplication, SchoolBranch, SchoolProfile, SchoolSubscription,
    SchoolSubscriptionPayment, SubscriptionPlan, SystemSetting,
    PlatformSupportContact, SchoolSupportTicket,
)
from accounts.models import SchoolMembership


class SchoolProfileForm(TenantModelForm):
    class Meta:
        model = SchoolProfile
        fields = [
            "name",
            "short_name",
            "motto",
            "registration_number",
            "school_type",
            "school_mode",
            "phone",
            "email",
            "website",
            "address",
            "logo",
            "currency",
        ]

        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Example: School Link Academy"}),
            "short_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Example: SLA"}),
            "motto": forms.TextInput(attrs={"class": "form-control", "placeholder": "Example: Education for Excellence"}),
            "registration_number": forms.TextInput(attrs={"class": "form-control"}),
            "school_type": forms.Select(attrs={"class": "form-select"}),
            "school_mode": forms.Select(attrs={"class": "form-select"}),
            "phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "+255..."}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "website": forms.URLInput(attrs={"class": "form-control", "placeholder": "https://example.com"}),
            "address": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "logo": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "currency": forms.TextInput(attrs={"class": "form-control"}),
        }


class SchoolBranchForm(TenantModelForm):
    class Meta:
        model = SchoolBranch
        fields = [
            "name",
            "code",
            "phone",
            "email",
            "address",
            "manager_name",
            "is_main_branch",
            "is_active",
        ]

        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Example: Main Campus"}),
            "code": forms.TextInput(attrs={"class": "form-control", "placeholder": "Example: MAIN"}),
            "phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "+255..."}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "address": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "manager_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Branch manager"}),
            "is_main_branch": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        school_id = current_school_id()
        if school_id and SchoolBranch.objects.filter(school_id=school_id, code=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("A branch with this code already exists in your school.")
        return code


class SystemSettingForm(TenantModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "default_currency",
            "academic_year_auto_create",
            "enable_sms_notifications",
            "enable_email_notifications",
            "enable_parent_portal",
            "enable_student_portal",
            "attendance_mode",
            "receipt_prefix",
            "invoice_prefix",
            "admission_prefix",
            "low_stock_alert_level",
        ]

        widgets = {
            "default_currency": forms.TextInput(attrs={"class": "form-control"}),
            "academic_year_auto_create": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "enable_sms_notifications": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "enable_email_notifications": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "enable_parent_portal": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "enable_student_portal": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "attendance_mode": forms.Select(attrs={"class": "form-select"}),
            "receipt_prefix": forms.TextInput(attrs={"class": "form-control"}),
            "invoice_prefix": forms.TextInput(attrs={"class": "form-control"}),
            "admission_prefix": forms.TextInput(attrs={"class": "form-control"}),
            "low_stock_alert_level": forms.NumberInput(attrs={"class": "form-control", "min": 0}),
        }


class UserPermissionForm(TenantModelForm):
    class Meta:
        model = SchoolMembership
        # Membership status is specific to the current school. Never edit the
        # global auth.User.is_active/is_staff/is_superuser from a school page.
        fields = ["is_active"]
        widgets = {"is_active": forms.CheckboxInput(attrs={"class": "form-check-input"})}


class PlatformSchoolCreateForm(forms.Form):
    school_name = forms.CharField(label=_("School name"), max_length=200, widget=forms.TextInput(attrs={"class": "form-control"}))
    school_short_name = forms.CharField(label=_("Short name"), max_length=80, required=False, widget=forms.TextInput(attrs={"class": "form-control"}))
    school_type = forms.ChoiceField(label=_("School type"), choices=SchoolProfile.SCHOOL_TYPE_CHOICES, widget=forms.Select(attrs={"class": "form-select"}))
    school_mode = forms.ChoiceField(label=_("School mode"), choices=SchoolProfile.SCHOOL_MODE_CHOICES, widget=forms.Select(attrs={"class": "form-select"}))
    school_email = forms.EmailField(label=_("School email"), required=False, widget=forms.EmailInput(attrs={"class": "form-control"}))
    school_phone = forms.CharField(label=_("School phone"), max_length=30, required=False, widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "07..."}))
    admin_username = forms.CharField(label=_("Administrator username"), max_length=150, widget=forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}))
    admin_name = forms.CharField(label=_("Administrator name"), max_length=150, required=False, widget=forms.TextInput(attrs={"class": "form-control"}))
    admin_email = forms.EmailField(label=_("Administrator email"), required=False, widget=forms.EmailInput(attrs={"class": "form-control"}))
    admin_password = forms.CharField(label=_("Administrator password"), widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}))
    trial_plan = forms.ModelChoiceField(
        label=_("Initial trial plan"), queryset=SubscriptionPlan.objects.none(), required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text=_("Optional. Assign an enforced trial now, or leave blank to assign a subscription later."),
    )
    trial_days = forms.IntegerField(
        label=_("Trial length (days)"), min_value=1, max_value=90, required=False, initial=14,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": 1, "max": 90}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["trial_plan"].queryset = SubscriptionPlan.objects.filter(is_active=True)

    def clean_trial_days(self):
        return self.cleaned_data.get("trial_days") or 14

    def clean_admin_username(self):
        username = self.cleaned_data["admin_username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("This username is already taken.")
        return username

    def clean_admin_password(self):
        password = self.cleaned_data["admin_password"]
        try:
            validate_password(password)
        except ValidationError as exc:
            raise forms.ValidationError(exc.messages) from exc
        return password


class PlatformSupportContactForm(forms.ModelForm):
    class Meta:
        model = PlatformSupportContact
        fields = ["phone", "whatsapp", "email", "opening_hours", "note"]
        widgets = {
            "phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "+255..."}),
            "whatsapp": forms.TextInput(attrs={"class": "form-control", "placeholder": "+255..."}),
            "email": forms.EmailInput(attrs={"class": "form-control", "placeholder": "support@example.com"}),
            "opening_hours": forms.TextInput(attrs={"class": "form-control"}),
            "note": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
        }


class SchoolSupportTicketForm(forms.ModelForm):
    class Meta:
        model = SchoolSupportTicket
        fields = ["category", "subject", "description"]
        widgets = {
            "category": forms.Select(attrs={"class": "form-select"}),
            "subject": forms.TextInput(attrs={"class": "form-control", "maxlength": 160}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 6, "maxlength": 3000}),
        }

    def clean_subject(self):
        value = self.cleaned_data["subject"].strip()
        if not value:
            raise forms.ValidationError(_("Please enter a subject."))
        return value

    def clean_description(self):
        value = self.cleaned_data["description"].strip()
        if not value:
            raise forms.ValidationError(_("Please describe the issue."))
        return value


class SchoolSupportReplyForm(forms.Form):
    message = forms.CharField(
        label=_("Reply"), max_length=3000,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 4, "maxlength": 3000}),
    )

    def clean_message(self):
        value = self.cleaned_data["message"].strip()
        if not value:
            raise forms.ValidationError(_("Please enter a message."))
        return value


class PlatformPlanForm(GroupedMoneyModelFormMixin, forms.ModelForm):
    annual_discount_months = forms.IntegerField(
        required=False, min_value=0, max_value=11, initial=2,
        help_text=_("Discount on annual billing: 2 means 12 months of access for the price of 10."),
        widget=forms.NumberInput(attrs={"class": "form-control", "min": 0, "max": 11}),
    )

    class Meta:
        model = SubscriptionPlan
        fields = ["code", "name", "description", "monthly_price", "requires_quote", "annual_discount_months",
                  "student_limit", "staff_limit", "branch_limit", "includes_parent_sms",
                  "includes_advanced_reports", "includes_homework", "includes_library",
                  "includes_inventory", "includes_hostel", "includes_transport",
                  "includes_discipline", "includes_payroll", "is_active"]
        widgets = {
            "code": forms.TextInput(attrs={"class": "form-control", "placeholder": "starter"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.TextInput(attrs={"class": "form-control"}),
            "monthly_price": forms.NumberInput(attrs={"class": "form-control", "min": 0}),
            "requires_quote": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "student_limit": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "staff_limit": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "branch_limit": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "includes_parent_sms": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "includes_advanced_reports": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_monthly_price(self):
        price = self.cleaned_data["monthly_price"]
        if price < 0:
            raise forms.ValidationError(_("Price cannot be negative."))
        return price

    def clean_annual_discount_months(self):
        value = self.cleaned_data.get("annual_discount_months")
        return 2 if value is None else value


class PlatformSubscriptionForm(GroupedMoneyModelFormMixin, forms.ModelForm):
    billing_cycle = forms.ChoiceField(
        choices=SchoolSubscription.BILLING_CYCLES, required=False, initial="monthly",
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text=_("An annual subscription uses the plan's discounted 12-month price."),
    )

    class Meta:
        model = SchoolSubscription
        fields = ["plan", "billing_cycle", "quoted_amount", "status", "starts_on", "ends_on", "grace_days", "notes"]
        widgets = {
            "plan": forms.Select(attrs={"class": "form-select"}),
            "quoted_amount": forms.NumberInput(attrs={"class": "form-control", "min": 0}),
            "status": forms.Select(attrs={"class": "form-select"}),
            "starts_on": forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
            "ends_on": forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
            "grace_days": forms.NumberInput(attrs={"class": "form-control", "min": 0, "max": 90}),
            "notes": forms.TextInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = SubscriptionPlan.objects.filter(is_active=True)
        self.fields["status"].choices = [
            (value, label) for value, label in SchoolSubscription.STATUS_CHOICES
            if value in ("trial", "active", "past_due")
        ]
        self.fields["ends_on"].required = False
        self.fields["ends_on"].help_text = _("Leave blank to calculate the last day of the selected billing period.")
        self.fields["quoted_amount"].required = False
        self.fields["quoted_amount"].help_text = _("Enter an agreed amount only for plans marked Request Quotation. This does not collect money.")

    def clean(self):
        values = super().clean()
        from .platform_services import last_day_of_billing_period

        values["billing_cycle"] = values.get("billing_cycle") or "monthly"
        start, end = values.get("starts_on"), values.get("ends_on")
        if start and end is None:
            values["ends_on"] = end = last_day_of_billing_period(start, values["billing_cycle"])
        if start and end and end < start:
            self.add_error("ends_on", _("Expiry must be after the start date."))
        if values.get("grace_days", 0) > 90:
            self.add_error("grace_days", _("Grace period cannot exceed 90 days."))
        plan = values.get("plan")
        quote = values.get("quoted_amount")
        if plan and plan.requires_quote and values.get("status") != "trial" and (quote is None or quote <= 0):
            self.add_error("quoted_amount", _("Enter the agreed positive quotation for this custom plan."))
        if plan and not plan.requires_quote and quote is not None:
            self.add_error("quoted_amount", _("Fixed-price plans calculate their own amount. Leave this field blank."))
        return values


class PlatformSubscriptionPaymentForm(GroupedMoneyModelFormMixin, forms.ModelForm):
    class Meta:
        model = SchoolSubscriptionPayment
        fields = ["subscription", "amount", "paid_on", "method", "reference", "notes"]
        widgets = {
            "subscription": forms.Select(attrs={"class": "form-select"}),
            "amount": forms.NumberInput(attrs={"class": "form-control", "min": "0.01"}),
            "paid_on": forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
            "method": forms.Select(attrs={"class": "form-select"}),
            "reference": forms.TextInput(attrs={"class": "form-control"}),
            "notes": forms.TextInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, school=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.school = school
        # Platform staff must pass the school explicitly. The optional default
        # allows generic form audits to instantiate the class, but never gives
        # them access to subscriptions from another school or to all schools.
        selected_id = school.pk if school is not None else current_school_id()
        self.fields["subscription"].queryset = (
            SchoolSubscription.objects.filter(school_id=selected_id).select_related("plan")
            if selected_id is not None else SchoolSubscription.objects.none()
        )

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise forms.ValidationError(_("Enter a positive payment amount."))
        return amount

    def clean_reference(self):
        reference = self.cleaned_data["reference"].strip()
        if self.school is None:
            raise forms.ValidationError(_("A school must be selected to record a payment."))
        if SchoolSubscriptionPayment.objects.filter(school=self.school, reference__iexact=reference).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("This payment reference was already recorded for this school."))
        return reference


class PublicSchoolApplicationForm(forms.ModelForm):
    website = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = SchoolApplication
        fields = ["school_name", "short_name", "school_type", "school_mode", "school_email",
                  "contact_name", "contact_email", "contact_phone", "requested_username",
                  "region", "district", "registration_number", "estimated_students", "applicant_role", "preferred_plan"]
        widgets = {
            "school_name": forms.TextInput(attrs={"class": "form-control"}),
            "short_name": forms.TextInput(attrs={"class": "form-control"}),
            "school_type": forms.Select(attrs={"class": "form-select"}),
            "school_mode": forms.Select(attrs={"class": "form-select"}),
            "school_email": forms.EmailInput(attrs={"class": "form-control"}),
            "contact_name": forms.TextInput(attrs={"class": "form-control"}),
            "contact_email": forms.EmailInput(attrs={"class": "form-control"}),
            "contact_phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "07..."}),
            "requested_username": forms.TextInput(attrs={"class": "form-control", "autocomplete": "off"}),
            "region": forms.TextInput(attrs={"class": "form-control"}),
            "district": forms.TextInput(attrs={"class": "form-control"}),
            "registration_number": forms.TextInput(attrs={"class": "form-control"}),
            "estimated_students": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "applicant_role": forms.TextInput(attrs={"class": "form-control"}),
            "preferred_plan": forms.TextInput(attrs={"class": "form-control"}),
        }

    def clean_preferred_plan(self):
        value = (self.cleaned_data.get("preferred_plan") or "").strip().lower()
        if value not in ("", "starter", "professional", "enterprise", "custom"):
            raise forms.ValidationError(_("Select a valid plan."))
        return value

    def clean_website(self):
        if self.cleaned_data["website"].strip():
            raise forms.ValidationError(_("Invalid application."))
        return ""

    def clean_requested_username(self):
        value = self.cleaned_data["requested_username"].strip()
        if User.objects.filter(username__iexact=value).exists():
            raise forms.ValidationError(_("This username is already in use."))
        return value

    def clean_contact_phone(self):
        from communications.services import normalize_tanzanian_number

        value = self.cleaned_data["contact_phone"]
        if not normalize_tanzanian_number(value):
            raise forms.ValidationError(_("Enter a valid Tanzania mobile number."))
        return value

    def clean(self):
        values = super().clean()
        email = values.get("contact_email")
        if email and SchoolApplication.objects.filter(status=SchoolApplication.PENDING, contact_email__iexact=email).exists():
            raise forms.ValidationError(_("An application from this email is already being reviewed."))
        return values


class PlatformApplicationDecisionForm(forms.Form):
    admin_password = forms.CharField(
        label=_("Temporary administrator password"), required=False,
        widget=forms.PasswordInput(attrs={"class": "form-control", "autocomplete": "new-password"}),
    )
    review_note = forms.CharField(label=_("Review note"), max_length=240, required=False,
                                  widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
    trial_plan = forms.ModelChoiceField(
        label=_("Initial trial plan"), queryset=SubscriptionPlan.objects.none(), required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        help_text=_("Optional. Assign an enforced trial when approving the school."),
    )
    trial_days = forms.IntegerField(
        label=_("Trial length (days)"), min_value=1, max_value=90, required=False, initial=14,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": 1, "max": 90}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["trial_plan"].queryset = SubscriptionPlan.objects.filter(is_active=True)

    def clean_trial_days(self):
        return self.cleaned_data.get("trial_days") or 14

    def clean_admin_password(self):
        password = self.cleaned_data.get("admin_password")
        if password:
            validate_password(password)
        return password
