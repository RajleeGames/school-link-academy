"""Parent self-service requests; every child selector is school/parent scoped."""

import re

from django import forms
from django.utils.translation import gettext_lazy as _

from schools.form_mixins import TenantModelForm
from students.models import Student

from .models import ParentProfileChangeRequest, SchoolCalendarEvent


class ParentConversationForm(forms.Form):
    student = forms.ModelChoiceField(queryset=Student.objects.none(), required=False,
                                     label=_("Child (optional)"), widget=forms.Select(attrs={"class": "form-select sl-search-select"}))
    subject = forms.CharField(max_length=160, widget=forms.TextInput(attrs={"class": "form-control"}))
    body = forms.CharField(max_length=2000, label=_("Message"), widget=forms.Textarea(attrs={"class": "form-control", "rows": 5}))

    def __init__(self, *args, parent=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = (
            Student.objects.filter(school_id=parent.school_id, parent_guardian_id=parent.pk)
            if parent else Student.objects.none()
        )


class ParentMessageForm(forms.Form):
    body = forms.CharField(max_length=2000, label=_("Reply"), widget=forms.Textarea(attrs={
        "class": "form-control", "rows": 4, "placeholder": _("Write a message..."),
    }))


class ParentProfileChangeForm(TenantModelForm):
    class Meta:
        model = ParentProfileChangeRequest
        fields = ["phone", "alternative_phone", "email", "address"]
        widgets = {
            "phone": forms.TextInput(attrs={"class": "form-control", "inputmode": "tel"}),
            "alternative_phone": forms.TextInput(attrs={"class": "form-control", "inputmode": "tel"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
            "address": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
        }

    def clean_phone(self):
        phone = self.cleaned_data["phone"].strip()
        digits = re.sub(r"\D", "", phone)
        if not 9 <= len(digits) <= 15:
            raise forms.ValidationError(_("Enter a valid contact number."))
        return phone

    def clean_alternative_phone(self):
        phone = self.cleaned_data["alternative_phone"].strip()
        if phone and not 9 <= len(re.sub(r"\D", "", phone)) <= 15:
            raise forms.ValidationError(_("Enter a valid contact number."))
        return phone


class ParentLeaveForm(forms.Form):
    student = forms.ModelChoiceField(queryset=Student.objects.none(), widget=forms.Select(attrs={
        "class": "form-select sl-search-select",
    }))
    start_date = forms.DateField(widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}))
    end_date = forms.DateField(widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}))
    reason = forms.CharField(max_length=800, widget=forms.Textarea(attrs={"class": "form-control", "rows": 4}))

    def __init__(self, *args, parent=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = (
            Student.objects.filter(school_id=parent.school_id, parent_guardian_id=parent.pk)
            if parent else Student.objects.none()
        )

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", _("End date cannot be before start date."))
        if start and end and (end - start).days > 90:
            self.add_error("end_date", _("Contact the school for leave longer than 90 days."))
        return data


class SchoolCalendarEventForm(TenantModelForm):
    class Meta:
        model = SchoolCalendarEvent
        fields = ["title", "description", "start_date", "end_date", "class_level", "is_published"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "start_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"class": "form-control", "type": "date"}, format="%Y-%m-%d"),
            "class_level": forms.Select(attrs={"class": "form-select sl-search-select"}),
            "is_published": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            self.add_error("end_date", _("End date cannot be before start date."))
        return data


class StaffRequestReviewForm(forms.Form):
    decision = forms.ChoiceField(choices=[("approved", _("Approve")), ("rejected", _("Reject"))],
                                 widget=forms.Select(attrs={"class": "form-select"}))
    review_note = forms.CharField(required=False, max_length=300,
                                  widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}))
