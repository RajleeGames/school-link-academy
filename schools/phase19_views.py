"""WorldLink-only delivery monitoring and manual school SMS credit control."""

from uuid import uuid4
from urllib.parse import urlencode

from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.db import transaction
from django.db.models import Count, F, Sum
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.core.paginator import Paginator
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from communications.models import (
    SchoolSMSConfiguration, SchoolSMSCreditMovement, SchoolSMSDispatchLog, SMSRecipient,
)
from communications.provider_balance import provider_wallet_balance
from .models import PlatformNotification, SchoolProfile


def _platform_staff(user):
    return user.is_authenticated and user.is_active and user.is_superuser


@user_passes_test(_platform_staff, login_url="login")
def platform_notifications(request):
    selected = request.GET.get("status", "all")
    statuses = {choice[0] for choice in PlatformNotification.STATUSES}
    if selected not in statuses | {"all"}:
        selected = "all"
    records = PlatformNotification.objects.select_related("application").all()
    if selected != "all":
        records = records.filter(status=selected)
    records = Paginator(records, 30).get_page(request.GET.get("page"))
    return render(request, "schools/platform_notifications.html", {
        "records": records, "selected": selected,
        "queued_count": PlatformNotification.objects.filter(status="queued").count(),
        "uncertain_count": PlatformNotification.objects.filter(status="unknown").count(),
        "email_enabled": settings.SCHOOLLINK_PLATFORM_EMAIL_ENABLED,
        "sms_enabled": settings.SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED,
    })


@user_passes_test(_platform_staff, login_url="login")
def platform_sms_balances(request):
    # School Link credits are internal allocations, NOT the external Beem wallet.
    # A GET never creates configurations, allocates credits or sends an SMS.
    search_term = request.GET.get("q", "").strip()[:100]
    schools = SchoolProfile.objects.order_by("name", "pk")
    existing = {
        config.school_id: config
        for config in SchoolSMSConfiguration.objects.select_related("school")
    }
    total_credits = sum(config.available_credits for config in existing.values())
    enabled_count = sum(1 for config in existing.values() if config.sending_enabled)
    campaign_counts = {
        row["school_id"]: row for row in SMSRecipient.all_objects.values("school_id").annotate(
            submitted=Count("pk", filter=Q(status=SMSRecipient.SUBMITTED)),
            queued=Count("pk", filter=Q(status=SMSRecipient.QUEUED)),
            issues=Count("pk", filter=Q(status__in=[SMSRecipient.FAILED, SMSRecipient.UNKNOWN, SMSRecipient.SKIPPED])),
        )
    }
    activation_counts = {
        row["school_id"]: row for row in SchoolSMSDispatchLog.objects.values("school_id").annotate(
            submitted=Count("pk", filter=Q(status=SchoolSMSDispatchLog.STATUS_SUBMITTED)),
            issues=Count("pk", filter=Q(status__in=[
                SchoolSMSDispatchLog.STATUS_REJECTED, SchoolSMSDispatchLog.STATUS_UNKNOWN,
                SchoolSMSDispatchLog.STATUS_BLOCKED,
            ])),
        )
    }
    credit_movements = {
        row["school_id"]: row for row in SchoolSMSCreditMovement.objects.values("school_id").annotate(
            credited=Sum("amount", filter=Q(amount__gt=0)),
            reserved=Sum("amount", filter=Q(amount__lt=0)),
        )
    }
    total_submitted = sum(row["submitted"] for row in campaign_counts.values()) + sum(
        row["submitted"] for row in activation_counts.values()
    )
    total_queued = sum(row["queued"] for row in campaign_counts.values())
    total_issues = sum(row["issues"] for row in campaign_counts.values()) + sum(
        row["issues"] for row in activation_counts.values()
    )
    total_reserved = -sum(row["reserved"] or 0 for row in credit_movements.values())
    if search_term:
        schools = schools.filter(Q(name__icontains=search_term) |
                                 Q(short_name__icontains=search_term))
    school_page = Paginator(schools, 20).get_page(request.GET.get("page"))
    configs = [existing.get(school.pk) or SchoolSMSConfiguration(school=school)
               for school in school_page]
    for config in configs:
        config.credit_reference = uuid4().hex
        config.adjust_reference = uuid4().hex
        campaign = campaign_counts.get(config.school_id, {})
        activation = activation_counts.get(config.school_id, {})
        usage = credit_movements.get(config.school_id, {})
        config.total_submitted = campaign.get("submitted", 0) + activation.get("submitted", 0)
        config.total_queued = campaign.get("queued", 0)
        config.total_issues = campaign.get("issues", 0) + activation.get("issues", 0)
        config.credits_reserved = -(usage.get("reserved") or 0)

    return render(request, "schools/platform_sms_balances.html", {
        "configurations": configs,
        "sender_approved": settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED,
        "shared_mode": settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE,
        "search_term": search_term,
        "school_count": SchoolProfile.objects.count(),
        "enabled_count": enabled_count,
        "total_credits": total_credits,
        "total_submitted": total_submitted,
        "total_queued": total_queued,
        "total_issues": total_issues,
        "total_reserved": total_reserved,
        "wallet": provider_wallet_balance(refresh=request.GET.get("wallet") == "1"),
        "school_page": school_page,
        "result_count": school_page.paginator.count,
    })


@user_passes_test(_platform_staff, login_url="login")
def platform_sms_school_detail(request, school_id):
    """Platform-only billing, failed submissions and OTP audit for one school."""
    school = get_object_or_404(SchoolProfile, pk=school_id)
    configuration = SchoolSMSConfiguration.objects.filter(school=school).first()
    movements = SchoolSMSCreditMovement.objects.filter(school=school).select_related("recorded_by").order_by("-pk")[:50]
    activation_events = SchoolSMSDispatchLog.objects.filter(school=school).order_by("-pk")[:50]
    campaign_errors = SMSRecipient.all_objects.filter(
        school_id=school.pk,
        status__in=[SMSRecipient.FAILED, SMSRecipient.UNKNOWN, SMSRecipient.SKIPPED],
    ).select_related("campaign")[:50]
    queued_sms = SMSRecipient.all_objects.filter(
        school_id=school.pk, status=SMSRecipient.QUEUED,
    ).count()
    return render(request, "schools/platform_sms_school_detail.html", {
        "school": school, "configuration": configuration,
        "movements": movements, "activation_events": activation_events,
        "campaign_errors": campaign_errors,
        "queued_sms": queued_sms,
        "campaign_submitted": SMSRecipient.all_objects.filter(school_id=school.pk, status=SMSRecipient.SUBMITTED).count(),
        "activation_submitted": SchoolSMSDispatchLog.objects.filter(
            school=school, status=SchoolSMSDispatchLog.STATUS_SUBMITTED,
        ).count(),
    })


@require_POST
@user_passes_test(_platform_staff, login_url="login")
def platform_sms_update(request, school_id):
    school = get_object_or_404(SchoolProfile, pk=school_id)
    config, config_created = SchoolSMSConfiguration.objects.get_or_create(school=school)
    action = request.POST.get("action")
    back = reverse("platform_sms_balances") + "?" + urlencode({
        "q": request.POST.get("return_q", "")[:100],
        "page": request.POST.get("return_page", "1")[:6],
    })
    if action == "credits":
        try:
            amount = int(request.POST.get("amount", ""))
        except (ValueError, TypeError):
            amount = 0
        reference = request.POST.get("reference", "")
        reason = request.POST.get("reason", "").strip()[:160]
        if not (1 <= amount <= 100000 and len(reference) == 32 and
                all(c in "0123456789abcdef" for c in reference) and reason):
            messages.error(request, _("Enter 1–100,000 credits, a reason and a valid form reference."))
            return redirect(back)
        with transaction.atomic():
            movement, created = SchoolSMSCreditMovement.objects.get_or_create(
                reference=reference,
                defaults={"school": school, "amount": amount,
                          "reason": reason, "recorded_by": request.user},
            )
            if created:
                SchoolSMSConfiguration.objects.filter(pk=config.pk).update(
                    available_credits=F("available_credits") + amount,
                )
        messages.success(request, _("School credits added.") if created else _("This allocation was already recorded."))
    elif action == "set_balance":
        try:
            target = int(request.POST.get("balance", ""))
        except (TypeError, ValueError):
            target = -1
        reason = request.POST.get("reason", "").strip()[:130]
        reference = request.POST.get("reference", "")
        if not (0 <= target <= 1000000 and reason and len(reference) == 32
                and all(c in "0123456789abcdef" for c in reference)):
            messages.error(request, _("Enter a valid new balance and a reason for the correction."))
            return redirect(back)
        try:
            with transaction.atomic():
                previous = SchoolSMSCreditMovement.objects.filter(reference=reference).first()
                if previous:
                    messages.info(request, _("This balance adjustment was already recorded."))
                else:
                    locked = SchoolSMSConfiguration.objects.select_for_update().get(pk=config.pk)
                    delta = target - locked.available_credits
                    if not delta:
                        messages.info(request, _("The school already has that balance."))
                    else:
                        changed = SchoolSMSConfiguration.objects.filter(
                            pk=config.pk, available_credits=locked.available_credits,
                        ).update(available_credits=F("available_credits") + delta)
                        if not changed:
                            raise ValidationError("Balance changed during adjustment.")
                        SchoolSMSCreditMovement.objects.create(
                            school=school, amount=delta, reference=reference,
                            reason=f"Admin balance correction: {reason}", recorded_by=request.user,
                        )
                        messages.success(request, _("School SMS balance corrected. The change is in the audit history."))
        except ValidationError:
            messages.error(request, _("The balance changed. Refresh and try again."))
    elif action == "sending":
        enabled = request.POST.get("enabled") == "yes"
        if not (settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE
                and settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED
                and (school.is_active or not enabled)):
            return HttpResponseForbidden("Shared sender must be enabled and provider-approved.")
        config.requested_sender = settings.SCHOOLLINK_DEFAULT_SMS_SENDER
        config.approved_sender = settings.SCHOOLLINK_DEFAULT_SMS_SENDER
        config.is_sender_approved = True
        config.sending_enabled = enabled
        config.full_clean()
        config.save()
        messages.success(request, _("School SMS sending settings updated."))
    else:
        return HttpResponseForbidden("Unsupported action.")
    return redirect(back)
