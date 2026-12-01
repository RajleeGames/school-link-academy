from django import forms
from schools.form_mixins import TenantModelForm
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
import hashlib
from django.utils.translation import gettext_lazy as _

from .models import ParentPortalDocument, ParentPortalNotice, UserProfile


class SchoolLoginForm(AuthenticationForm):
    username = forms.CharField(
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Phone number, email or username",
            "autofocus": True,
            "autocomplete": "username",
        })
    )

    password = forms.CharField(
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "placeholder": "Enter password",
            "autocomplete": "current-password",
        })
    )

    def clean(self):
        from .identity import resolve_verified_login

        typed = (self.cleaned_data.get("username") or "").strip()
        # Generic throttling applies equally to existing and non-existing
        # identities. A shared cache (e.g. Redis) is required with multi-worker
        # production deployments; local memory is only a development fallback.
        source = (self.request.META.get("REMOTE_ADDR", "") if self.request else "")[:60]
        fingerprint = hashlib.sha256(f"{source}|{typed.lower()}".encode()).hexdigest()
        key = f"sl:login:failed:{fingerprint}"
        if (cache.get(key) or 0) >= 10:
            raise ValidationError("Too many login attempts. Please wait 15 minutes.")
        linked = resolve_verified_login(typed)
        if linked is not None:
            # Keep the existing Django user model and its password/session
            # security.  Only VERIFIED contacts can resolve to that user.
            self.cleaned_data["username"] = linked.username
        try:
            cleaned = super().clean()
        except ValidationError:
            if not cache.add(key, 1, timeout=900):
                try:
                    cache.incr(key)
                except ValueError:
                    cache.set(key, 1, timeout=900)
            raise
        cache.delete(key)
        return cleaned


class UserProfileRoleForm(TenantModelForm):
    class Meta:
        model = UserProfile
        fields = [
            "role",
            "phone",
            "must_change_password",
            "is_active_profile",
        ]

        widgets = {
            "role": forms.Select(attrs={"class": "form-select"}),
            "phone": forms.TextInput(attrs={
                "class": "form-control",
                "placeholder": "+255..."
            }),
            "must_change_password": forms.CheckboxInput(attrs={
                "class": "form-check-input"
            }),
            "is_active_profile": forms.CheckboxInput(attrs={
                "class": "form-check-input"
            }),
        }


class CreateParentLoginForm(forms.Form):
    confirm_phone = forms.BooleanField(
        label=_("I have confirmed this mobile number belongs to the parent or guardian."),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, parent=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.parent = parent

    def clean(self):
        from .identity import normalize_phone
        from .models import VerifiedLoginContact
        from students.models import ParentGuardian

        cleaned = super().clean()
        number = normalize_phone(self.parent.phone if self.parent else "")
        if not number:
            raise forms.ValidationError(
                "Enter a valid Tanzanian mobile number on the guardian's profile before creating their login."
            )
        if VerifiedLoginContact.objects.filter(kind="phone", value=number).exists():
            raise forms.ValidationError("This phone is already the verified login for another account.")
        # Pending activation also must resolve to exactly one guardian. Other
        # directory contacts may share a number; only pending logins cannot.
        other_pending = ParentGuardian.all_objects.filter(
            user__isnull=False, user__account_profile__role="parent",
            user__account_profile__phone="+" + number,
        ).exclude(pk=self.parent.pk)
        for guardian in other_pending.select_related("user"):
            if not guardian.user.has_usable_password() and normalize_phone(guardian.phone) == number:
                raise forms.ValidationError("Another pending parent login already uses this number.")
        cleaned["normalized_phone"] = number
        return cleaned


class AdminUserPasswordResetForm(forms.Form):
    new_password = forms.CharField(
        label="New Password",
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "placeholder": "Enter new password",
            "autocomplete": "new-password",
        })
    )

    confirm_password = forms.CharField(
        label="Confirm Password",
        widget=forms.PasswordInput(attrs={
            "class": "form-control",
            "placeholder": "Confirm new password",
            "autocomplete": "new-password",
        })
    )

    must_change_password = forms.BooleanField(
        label="Require user to change password after login",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={
            "class": "form-check-input",
        })
    )

    def clean(self):
        cleaned_data = super().clean()

        new_password = cleaned_data.get("new_password")
        confirm_password = cleaned_data.get("confirm_password")

        if new_password and confirm_password and new_password != confirm_password:
            raise forms.ValidationError("Passwords do not match.")

        if new_password:
            validate_password(new_password)

        return cleaned_data


class ParentPortalNoticeForm(TenantModelForm):
    class Meta:
        model = ParentPortalNotice
        fields = ["title", "body", "student", "class_level", "is_published"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "body": forms.Textarea(attrs={"class": "form-control", "rows": 5}),
            "student": forms.Select(attrs={"class": "form-select"}),
            "class_level": forms.Select(attrs={"class": "form-select"}),
            "is_published": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


class ParentPortalDocumentForm(TenantModelForm):
    class Meta:
        model = ParentPortalDocument
        fields = ["title", "description", "category", "document", "student", "class_level", "is_published"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.TextInput(attrs={"class": "form-control"}),
            "category": forms.Select(attrs={"class": "form-select"}),
            "document": forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".pdf,.png,.jpg,.jpeg"}),
            "student": forms.Select(attrs={"class": "form-select"}),
            "class_level": forms.Select(attrs={"class": "form-select"}),
            "is_published": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_document(self):
        upload = self.cleaned_data["document"]
        if upload and upload.size > 5 * 1024 * 1024:
            raise forms.ValidationError("Documents must be 5 MB or smaller.")
        return upload
