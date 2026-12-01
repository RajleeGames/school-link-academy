from django.contrib import admin
from .models import (
    SchoolSMSConfiguration, ParentSMSConsent, SMSTemplate, SMSCampaign, SMSRecipient,
    SMSAutomationRule, SMSAutomationEvent,
)


class PlatformOnlySMSAdmin(admin.ModelAdmin):
    """Never expose one school's SMS records to Django staff in another school."""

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


@admin.register(SchoolSMSConfiguration)
class SchoolSMSConfigurationAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "requested_sender", "approved_sender", "is_sender_approved", "sending_enabled")
    list_filter = ("is_sender_approved", "sending_enabled")

    def save_model(self, request, obj, form, change):
        # Sender approval always requires an actual WorldLink platform superuser.
        if not request.user.is_superuser:
            raise PermissionError("School Link platform administrator required to approve sender names.")
        super().save_model(request, obj, form, change)


@admin.register(ParentSMSConsent)
class ParentSMSConsentAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "parent", "has_consented", "source", "updated_at")
    list_filter = ("school", "has_consented")


@admin.register(SMSTemplate)
class SMSTemplateAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "title", "is_active")


@admin.register(SMSCampaign)
class SMSCampaignAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "name", "status", "sender_snapshot", "created_at")


@admin.register(SMSRecipient)
class SMSRecipientAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "campaign", "phone", "status", "attempts")
    list_filter = ("school", "status")


@admin.register(SMSAutomationRule)
class SMSAutomationRuleAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "event_key", "is_enabled", "days_before_due")
    list_filter = ("school", "event_key", "is_enabled")


@admin.register(SMSAutomationEvent)
class SMSAutomationEventAdmin(PlatformOnlySMSAdmin):
    list_display = ("school", "rule", "source_id", "parent", "created_at")
    list_filter = ("school", "rule__event_key")
