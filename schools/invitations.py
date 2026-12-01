"""Expiring one-use admin setup links based on Django's signed reset tokens."""

from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.urls import reverse, reverse_lazy
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


def school_admin_invitation_url(request, user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return request.build_absolute_uri(reverse("school_admin_invite", args=[uid, token]))


class SchoolAdminSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.update({"class": "form-control", "autocomplete": "new-password"})


class SchoolAdminInviteView(auth_views.PasswordResetConfirmView):
    template_name = "schools/admin_invitation.html"
    success_url = reverse_lazy("login")
    form_class = SchoolAdminSetPasswordForm

    def form_valid(self, form):
        response = super().form_valid(form)
        profile = getattr(form.user, "account_profile", None)
        if profile is not None and profile.must_change_password:
            profile.must_change_password = False
            profile.save(update_fields=["must_change_password"])
        messages.success(self.request, "Password created. You can now sign in to your school.")
        return response
