from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from academics.models import ClassLevel
from schools.tenancy import current_school_id
from .models import SMSTemplate, SMSCampaign, SchoolSMSConfiguration, SMSAutomationRule
from .services import validate_sms_body, valid_sender_name
from .automation import AUTOMATION_TAGS


class SMSCampaignForm(forms.ModelForm):
    class Meta:
        model = SMSCampaign
        fields = ["name", "audience", "class_level", "body"]
        labels = {
            "name": _("Campaign name"), "audience": _("Recipients"),
            "class_level": _("Class"), "body": _("SMS message"),
        }
        widgets = {"body": forms.Textarea(attrs={"rows": 5, "placeholder": _("Dear {{name}}, ...")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        school_id = current_school_id()
        # The automation audience is reserved for server-generated batches;
        # the school campaign composer must never offer it as a manual choice.
        self.fields["audience"].choices = [
            (value, label) for value, label in SMSCampaign.AUDIENCE if value != "automatic"
        ]
        self.fields["class_level"].queryset = ClassLevel.objects.filter(school_id=school_id) if school_id else ClassLevel.objects.none()
        self.fields["class_level"].required = False
        for field in self.fields.values():
            field.widget.attrs.setdefault("class", "form-select" if isinstance(field, forms.ModelChoiceField) or isinstance(field, forms.ChoiceField) else "form-control")

    def clean_body(self):
        body = self.cleaned_data["body"]
        validate_sms_body(body)
        return body

    def clean(self):
        data = super().clean()
        if data.get("audience") == "class" and not data.get("class_level"):
            self.add_error("class_level", _("Select a class for this audience."))
        if data.get("audience") != "class":
            data["class_level"] = None
        return data


class SMSTemplateForm(forms.ModelForm):
    class Meta:
        model = SMSTemplate
        fields = ["title", "body", "is_active"]
        labels = {"title": _("Template name"), "body": _("SMS message"), "is_active": _("Active")}
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}

    def clean_body(self):
        body = self.cleaned_data["body"]
        validate_sms_body(body)
        return body


class SMSSenderRequestForm(forms.ModelForm):
    class Meta:
        model = SchoolSMSConfiguration
        fields = ["requested_sender"]
        labels = {"requested_sender": _("Requested sender name")}

    def clean_requested_sender(self):
        name = self.cleaned_data["requested_sender"].strip()
        if name and not valid_sender_name(name):
            raise ValidationError(_("Use 3–11 letters, numbers or spaces."))
        return name


class SMSAutomationRuleForm(forms.ModelForm):
    class Meta:
        model = SMSAutomationRule
        fields = ["is_enabled", "days_before_due", "body"]
        labels = {
            "is_enabled": _("Enable notification rule"),
            "days_before_due": _("Days before fee due date"),
            "body": _("Notification message"),
        }
        widgets = {
            "body": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "days_before_due": forms.NumberInput(attrs={"class": "form-control", "min": 0, "max": 60}),
            "is_enabled": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_days_before_due(self):
        value = self.cleaned_data["days_before_due"]
        if value > 60:
            raise ValidationError(_("Choose a value between 0 and 60 days."))
        return value

    def clean_body(self):
        body = self.cleaned_data["body"]
        validate_sms_body(body, allowed_tags=AUTOMATION_TAGS)
        return body
