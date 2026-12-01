import re

from django.conf import settings
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render

from .models import SchoolProfile
from .tenancy import school_context


class SchoolTenantMiddleware:
    """Resolve one authorized school per request and isolate scoped models."""

    PUBLIC_PATHS = ("/login/", "/logout/", "/i18n/", "/static/", "/integrations/website/applications/", "/school-invite/", "/parent-activate/")
    CHOICE_PATH = "/school/select/"
    PLATFORM_PATH = "/platform/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.school = None
        path = request.path_info
        if request.user.is_authenticated and path not in ("/password/change/", "/logout/") and not path.startswith(("/static/", "/i18n/")):
            profile = getattr(request.user, "account_profile", None)
            if profile is not None and profile.must_change_password:
                return redirect("password_change")
        if path.startswith(self.PUBLIC_PATHS):
            return self.get_response(request)

        # The project has its own school-role UI. Django's built-in admin
        # contains global User/Group objects, so granting a school employee
        # `is_staff` must not provide an alternative route around tenant
        # permissions. It is reserved for WorldLink platform superusers.
        if path == "/admin" or path.startswith("/admin/"):
            if not request.user.is_authenticated:
                return redirect("login")
            if not request.user.is_active or not request.user.is_superuser:
                return HttpResponseForbidden("School Link platform administrators only.")

        # Account recovery and verification are identity-wide operations, not
        # school data. Keep them reachable without school membership and when
        # a school's subscription is in read-only mode.
        if path in ("/password/change/", "/account/security/"):
            with school_context(None):
                return self.get_response(request)

        if path.startswith(self.PLATFORM_PATH):
            if not request.user.is_authenticated or not request.user.is_superuser:
                return HttpResponseForbidden("School Link platform administrators only.")
            with school_context(None):
                return self.get_response(request)

        if path.startswith(self.CHOICE_PATH):
            if not request.user.is_authenticated:
                return redirect("login")
            with school_context(None):
                return self.get_response(request)

        if not request.user.is_authenticated:
            with school_context(None):
                return self.get_response(request)

        if not getattr(settings, "SCHOOLLINK_MULTI_SCHOOL_ENABLED", False):
            if SchoolProfile.objects.order_by("pk").values_list("pk", flat=True)[1:2].exists():
                return HttpResponse(
                    "School Link remains in safe mode until multi-school workflows "
                    "and private media are verified. Contact platform support.",
                    status=503, content_type="text/plain; charset=utf-8",
                )

        school = self._resolve_school(request)
        if school is None:
            if not request.user.is_superuser and not request.user.school_memberships.filter(is_active=True).exists():
                return HttpResponseForbidden("Your account has no active school membership.")
            return redirect("school_select")

        request.school = school
        with school_context(school.pk):
            from .platform_services import (
                capacity_reached, enforced_school_plan, feature_enabled,
                feature_for_path, subscription_access, subscription_rules_enforced,
            )

            # Renewal and technical support must remain reachable even when
            # a school subscription is past its read-only grace period.
            if (subscription_rules_enforced(school)
                    and request.method not in ("GET", "HEAD", "OPTIONS")
                    and not path.startswith("/school/help/")):
                if subscription_access(school)["state"] == "read_only":
                    return render(request, "schools/subscription_feature_locked.html", {
                        "reason": "read_only",
                    }, status=403)
            if enforced_school_plan(school) is not None:

                module = feature_for_path(path)
                if module and not feature_enabled(school, module):
                    return render(request, "schools/subscription_feature_locked.html", {
                        "reason": "module", "module_name": module.replace("_", " ").title(),
                    }, status=403)
                # A second school or another active record must not count
                # against this school's capacity. Updates remain possible.
                add_paths = {
                    "/students/add/": ("student", "status", "active"),
                    "/staff/add/": ("staff", "status", "active"),
                    "/school/branches/add/": ("branch", "is_active", "on"),
                }
                if request.method == "POST" and path in add_paths:
                    kind, status_field, active_value = add_paths[path]
                    should_count = (request.POST.get(status_field, active_value) == active_value)
                    if should_count and capacity_reached(school, kind):
                        return render(request, "schools/subscription_feature_locked.html", {
                            "reason": "capacity", "module_name": kind.title(),
                        }, status=403)
                if request.method == "POST":
                    for pattern, kind, model_path, field, active_value in (
                        (r"/students/(\d+)/edit/", "student", "students.Student", "status", "active"),
                        (r"/staff/(\d+)/edit/", "staff", "staff.StaffProfile", "status", "active"),
                        (r"/school/branches/(\d+)/edit/", "branch", "schools.SchoolBranch", "is_active", "on"),
                    ):
                        match = re.fullmatch(pattern, path)
                        if not match or request.POST.get(field) != active_value:
                            continue
                        from django.apps import apps

                        app_label, model_name = model_path.split(".")
                        model = apps.get_model(app_label, model_name)
                        manager = model.all_objects if hasattr(model, "all_objects") else model.objects
                        previous = manager.filter(pk=match.group(1), school_id=school.pk).values_list(field, flat=True).first()
                        if previous is not None and previous not in (active_value, True) and capacity_reached(school, kind):
                            return render(request, "schools/subscription_feature_locked.html", {
                                "reason": "capacity", "module_name": kind.title(),
                            }, status=403)
                        break
            return self.get_response(request)

    @staticmethod
    def _resolve_school(request):
        allowed = SchoolProfile.objects.filter(is_active=True)
        if not request.user.is_superuser:
            allowed = allowed.filter(memberships__user=request.user, memberships__is_active=True)
        selected = request.session.get("schoollink_school_id")
        if selected:
            school = allowed.filter(pk=selected).first()
            if school is not None:
                return school
            request.session.pop("schoollink_school_id", None)
        schools = list(allowed[:2])
        return schools[0] if len(schools) == 1 else None
