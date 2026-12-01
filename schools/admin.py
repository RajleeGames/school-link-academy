from django.contrib import admin

from .models import (PlatformNotification, SchoolApplication, SchoolBranch, SchoolProfile, SchoolSubscription,
                     SchoolSubscriptionPayment, SubscriptionPlan, SystemSetting)


class PlatformProtectedAdmin(admin.ModelAdmin):
    """A Django staff account must never bypass the tenant-aware platform UI."""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser


@admin.register(SchoolProfile)
class SchoolProfileAdmin(PlatformProtectedAdmin):
    def has_add_permission(self, request):
        # School onboarding (including administrator + defaults) is handled by
        # the WorldLink platform form, not by a bare admin model insert.
        return super().has_add_permission(request) and not SchoolProfile.objects.exists()

    list_display = (
        "name",
        "school_type",
        "school_mode",
        "phone",
        "email",
        "is_active",
    )
    search_fields = ("name", "phone", "email", "registration_number")
    list_filter = ("school_type", "school_mode", "is_active")


@admin.register(SchoolBranch)
class SchoolBranchAdmin(PlatformProtectedAdmin):
    # Platform superusers must select the owning school explicitly. Never
    # silently attach a branch to the first registered school.
    list_filter = ("school", "is_main_branch", "is_active")

    list_display = (
        "school",
        "name",
        "code",
        "phone",
        "manager_name",
        "is_main_branch",
        "is_active",
    )
    search_fields = ("name", "code", "phone", "manager_name")


@admin.register(SystemSetting)
class SystemSettingAdmin(PlatformProtectedAdmin):
    list_filter = ("school",)

    list_display = (
        "school",
        "default_currency",
        "attendance_mode",
        "enable_sms_notifications",
        "enable_parent_portal",
        "enable_student_portal",
    )


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(PlatformProtectedAdmin):
    list_display = ("name", "code", "monthly_price", "student_limit", "is_active")


@admin.register(SchoolSubscription)
class SchoolSubscriptionAdmin(PlatformProtectedAdmin):
    list_display = ("school", "plan", "status", "starts_on", "ends_on")
    list_filter = ("status", "plan")


@admin.register(SchoolSubscriptionPayment)
class SchoolSubscriptionPaymentAdmin(PlatformProtectedAdmin):
    list_display = ("school", "subscription", "amount", "paid_on", "method", "reference")
    list_filter = ("school", "method")


@admin.register(SchoolApplication)
class SchoolApplicationAdmin(PlatformProtectedAdmin):
    list_display = ("school_name", "contact_email", "status", "created_at")
    list_filter = ("status",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PlatformNotification)
class PlatformNotificationAdmin(PlatformProtectedAdmin):
    list_display = ("application", "event", "channel", "status", "attempts", "created_at")
    list_filter = ("event", "channel", "status")
    readonly_fields = ("application", "event", "channel", "destination", "status",
                       "attempts", "provider_reference", "error", "created_at", "sent_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
