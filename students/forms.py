from django import forms
from django.utils.translation import gettext_lazy as _
from schools.form_mixins import TenantModelForm

from .models import ParentGuardian, Student


class GuardianStudentLinkForm(forms.Form):
    student = forms.ModelChoiceField(
        label="Student", queryset=Student.objects.none(),
        widget=forms.Select(attrs={"class": "form-select sl-search-select", "data-placeholder": "Find student by name or admission number"}),
    )
    confirm_reassignment = forms.BooleanField(
        label="I verified the guardian change and confirm replacing the current primary guardian",
        required=False, widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, school=None, guardian=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.guardian = guardian
        self.fields["student"].queryset = (
            Student.objects.filter(school=school).select_related("parent_guardian", "class_level")
            if school is not None else Student.objects.none()
        )
        self.fields["student"].label_from_instance = (
            lambda student: f"{student.full_name} · {student.admission_number} · {student.class_level.name}"
        )

    def clean(self):
        data = super().clean()
        student = data.get("student")
        if student and self.guardian and student.parent_guardian_id != self.guardian.pk:
            if not data.get("confirm_reassignment"):
                self.add_error("confirm_reassignment", "Verify the existing guardian before changing this student's parent portal access.")
        return data


class ParentGuardianForm(TenantModelForm):
    # Accept pasted NIDA values with separators, then normalize to the exact
    # 20-digit value persisted by the model's 20-character field.
    nida_number = forms.CharField(
        required=False, max_length=32,
        widget=forms.TextInput(attrs={
            "class": "form-control", "placeholder": "20 digits (optional)",
            "inputmode": "numeric", "autocomplete": "off", "maxlength": "32",
        }),
    )

    class Meta:
        model = ParentGuardian
        fields = [
            "full_name",
            "relationship",
            "phone",
            "alternative_phone",
            "email",
            "nida_number",
            "residential_area",
            "address",
            "occupation",
            "emergency_contact_name",
            "emergency_contact_relationship",
            "emergency_contact_phone",
        ]

        widgets = {
            "full_name": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Parent / guardian full name",
            }),
            "relationship": forms.Select(attrs={
                "class": "form-select",
            }),
            "phone": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "+255...",
            }),
            "alternative_phone": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Optional",
            }),
            "email": forms.EmailInput(attrs={
                "class": "form-control",
                "placeholder": "Optional email",
            }),
            "residential_area": forms.TextInput(attrs={
                "class": "form-control", "placeholder": "Street, village, ward or neighbourhood",
            }),
            "address": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 2,
            }),
            "occupation": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Optional",
            }),
            "emergency_contact_name": forms.TextInput(attrs={
                "class": "form-control", "placeholder": "Alternative contact full name",
            }),
            "emergency_contact_relationship": forms.TextInput(attrs={
                "class": "form-control", "placeholder": "Aunt, uncle, grandparent...",
            }),
            "emergency_contact_phone": forms.TextInput(attrs={
                "class": "form-control", "placeholder": "+255...",
            }),
        }

    def clean_nida_number(self):
        nida = self.cleaned_data.get("nida_number", "").strip().replace(" ", "").replace("-", "")
        if nida and (len(nida) != 20 or not nida.isascii() or not nida.isdecimal()):
            raise forms.ValidationError(_("Enter 20 digits for NIDA, or leave it blank."))
        return nida

    def clean(self):
        values = super().clean()
        contact_name = (values.get("emergency_contact_name") or "").strip()
        contact_phone = (values.get("emergency_contact_phone") or "").strip()
        if contact_name and not contact_phone:
            self.add_error("emergency_contact_phone", _("Enter the emergency contact phone number."))
        elif contact_phone and not contact_name:
            self.add_error("emergency_contact_name", _("Enter the emergency contact name."))
        return values


class StudentForm(TenantModelForm):
    class Meta:
        model = Student
        fields = [
            "admission_number",
            "first_name",
            "middle_name",
            "last_name",
            "gender",
            "date_of_birth",
            "class_level",
            "stream",
            "parent_guardian",
            "boarding_status",
            "previous_school",
            "medical_notes",
            "address",
            "photo",
            "status",
            "admission_date",
        ]

        widgets = {
            "admission_number": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "Example: SLA-0001",
            }),
            "first_name": forms.TextInput(attrs={
                "class": "form-control",
            }),
            "middle_name": forms.TextInput(attrs={
                "class": "form-control",
            }),
            "last_name": forms.TextInput(attrs={
                "class": "form-control",
            }),
            "gender": forms.Select(attrs={
                "class": "form-select",
            }),
            "date_of_birth": forms.DateInput(attrs={
                "class": "form-control",
                "type": "date",
            }),

            # Keep these normal because they are not too many.
            "class_level": forms.Select(attrs={
                "class": "form-select",
            }),
            "stream": forms.Select(attrs={
                "class": "form-select",
            }),

            # Searchable because parents can be many.
            "parent_guardian": forms.Select(attrs={
                "class": "form-select sl-search-select",
                "data-placeholder": "Search parent by name or phone...",
            }),

            "boarding_status": forms.Select(attrs={
                "class": "form-select",
            }),
            "previous_school": forms.TextInput(attrs={
                "class": "form-control",
            }),
            "medical_notes": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 2,
            }),
            "address": forms.Textarea(attrs={
                "class": "form-control",
                "rows": 2,
            }),
            "photo": forms.ClearableFileInput(attrs={
                "class": "form-control",
            }),
            "status": forms.Select(attrs={
                "class": "form-select",
            }),
            "admission_date": forms.DateInput(attrs={
                "class": "form-control",
                "type": "date",
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Normal dropdown labels
        if "class_level" in self.fields:
            self.fields["class_level"].empty_label = "Select class"

        if "stream" in self.fields:
            self.fields["stream"].empty_label = "Select stream"

        # Searchable dropdown label
        if "parent_guardian" in self.fields:
            self.fields["parent_guardian"].empty_label = "Search / select parent"

    def clean(self):
        values = super().clean()
        class_level, stream = values.get("class_level"), values.get("stream")
        if class_level and stream and stream.class_level_id != class_level.pk:
            self.add_error("stream", "Choose a stream belonging to the selected class.")
        return values
