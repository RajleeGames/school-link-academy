from django.contrib import messages
from datetime import date
from io import StringIO
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command, CommandError
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.decorators import permission_required
from audit.utils import log_audit
from students.models import ParentGuardian
from .forms import SMSAutomationRuleForm, SMSCampaignForm, SMSSenderRequestForm, SMSTemplateForm
from .models import ParentSMSConsent, SMSAutomationRule, SMSCampaign, SMSRecipient, SchoolSMSConfiguration, SMSTemplate
from .services import normalize_tanzanian_number, plan_recipients, queue_campaign
from .automation import get_school_rules, is_development_preview, plan_automation, queue_automation


def configuration_for(school):
    config, _ = SchoolSMSConfiguration.objects.get_or_create(school=school)
    return config


def development_contacts_enabled():
    # Derived server side. No browser query flag can relax the live rules.
    return bool(settings.SCHOOLLINK_SMS_DEVELOPMENT_MODE and settings.DEBUG and not settings.SCHOOLLINK_SMS_LIVE_ENABLED)


def school_sms_live_ready(config):
    """No web form can enable live sending; all server and school gates apply."""
    return bool(
        settings.SCHOOLLINK_SMS_LIVE_ENABLED
        and settings.SCHOOLLINK_BEEM_API_KEY and settings.SCHOOLLINK_BEEM_SECRET_KEY
        and config and config.sending_enabled and config.is_sender_approved
        and config.available_credits > 0
        and (
            settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED
            and config.approved_sender == settings.SCHOOLLINK_DEFAULT_SMS_SENDER
            if settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE
            else config.approved_sender and config.approved_sender == config.requested_sender
        )
    )


@permission_required("sms.view")
def sms_home(request):
    config = configuration_for(request.school)
    campaigns = SMSCampaign.objects.filter(school=request.school).annotate(
        total=Count("recipients"), submitted=Count("recipients", filter=Q(recipients__status="submitted")),
        pending=Count("recipients", filter=Q(recipients__status="queued")),
        issues=Count("recipients", filter=Q(recipients__status__in=[SMSRecipient.FAILED, SMSRecipient.UNKNOWN])),
    )[:30]
    return render(request, "communications/home.html", {
        "campaigns": campaigns, "config": config,
        "send_ready": school_sms_live_ready(config),
        "parents_total": ParentGuardian.objects.count(),
        "consented_total": ParentSMSConsent.objects.filter(has_consented=True).count(),
        "development_mode": development_contacts_enabled(),
    })


@permission_required("sms.manage")
def sms_compose(request):
    form = SMSCampaignForm(request.POST or None)
    preview = None
    development_mode = development_contacts_enabled()
    if request.method == "POST" and form.is_valid():
        try:
            preview = plan_recipients(
                school=request.school, audience=form.cleaned_data["audience"],
                class_level=form.cleaned_data["class_level"], body=form.cleaned_data["body"],
                include_unconsented=development_mode,
            )
            if request.POST.get("action") == "queue":
                if not preview["eligible"]:
                    if preview["too_long"]:
                        form.add_error(None, _("Shorten the message. Its school heading or personalized text exceeds 480 characters."))
                    else:
                        form.add_error(None, _("No valid parent phone numbers found for this audience."))
                else:
                    with transaction.atomic():
                        campaign = form.save(commit=False)
                        campaign.school = request.school
                        campaign.created_by = request.user
                        campaign.development_only = development_mode
                        campaign.save()
                        queued = queue_campaign(campaign)
                        log_audit(request, "create", obj=campaign, message=f"Queued {queued['eligible']} parent SMS records; development_only={development_mode}")
                    messages.success(request, _("Preview campaign saved. No SMS has been sent.") if development_mode else _("Campaign queued. No SMS has been sent."))
                    return redirect("sms_campaign_detail", pk=campaign.pk)
        except ValidationError as exc:
            form.add_error(None, exc)
    return render(request, "communications/compose.html", {
        "form": form, "preview": preview,
        "school_name": request.school.name,
        "templates": SMSTemplate.objects.filter(is_active=True),
        "development_mode": development_mode,
    })


@permission_required("sms.view")
def sms_campaign_detail(request, pk):
    campaign = get_object_or_404(SMSCampaign.objects, pk=pk)
    config = configuration_for(request.school)
    recipients = SMSRecipient.objects.filter(campaign=campaign).select_related("parent")[:500]
    counts = {status: SMSRecipient.objects.filter(campaign=campaign, status=status).count()
              for status, _ in SMSRecipient.STATUS}
    return render(request, "communications/detail.html", {
        "campaign": campaign, "recipients": recipients, "counts": counts,
        "total": sum(counts.values()),
        "available_credits": config.available_credits,
        "send_ready": school_sms_live_ready(config) and not campaign.development_only,
    })


@require_POST
@permission_required("sms.manage")
def sms_campaign_send_now(request, pk):
    """Submit a small, explicitly confirmed live batch from THIS school/campaign.

    The existing worker owns consent checks, atomic credit reservations and
    provider submission. Do not turn page visits into implicit sends.
    """
    campaign = get_object_or_404(SMSCampaign.objects, pk=pk)
    config = configuration_for(request.school)
    if campaign.development_only or campaign.status != SMSCampaign.QUEUED:
        messages.error(request, _("Only a queued, real SMS campaign can be sent."))
        return redirect("sms_campaign_detail", pk=pk)
    if not school_sms_live_ready(config):
        messages.error(request, _("Live SMS is unavailable. Check the school balance, sender approval and server settings."))
        return redirect("sms_campaign_detail", pk=pk)
    if request.POST.get("confirm_live") != "yes":
        return HttpResponseForbidden(_("Confirm live SMS submission before sending."))
    try:
        limit = int(request.POST.get("limit", "5"))
    except (ValueError, TypeError):
        limit = 0
    if not (1 <= limit <= 10):
        messages.error(request, _("Choose between 1 and 10 SMS per batch."))
        return redirect("sms_campaign_detail", pk=pk)
    output = StringIO()
    try:
        call_command(
            "process_school_sms", school=request.school.pk,
            campaign=campaign.pk, limit=limit, live=True, stdout=output,
        )
    except CommandError:
        messages.error(request, _("Could not submit SMS. Check school credits and sender settings."))
        return redirect("sms_campaign_detail", pk=pk)
    log_audit(request, "update", obj=campaign,
              message=f"Live SMS batch requested for school {request.school.pk}; maximum {limit} recipients")
    messages.success(request, _("The SMS request finished. See accepted, rejected and uncertain results below. Do not retry uncertain messages until Beem has been checked."))
    return redirect("sms_campaign_detail", pk=pk)


@require_POST
@permission_required("sms.manage")
def sms_campaign_state(request, pk):
    campaign = get_object_or_404(SMSCampaign.objects, pk=pk)
    action = request.POST.get("action")
    if action == "pause" and campaign.status == SMSCampaign.QUEUED:
        campaign.status = SMSCampaign.PAUSED
    elif action == "resume" and campaign.status == SMSCampaign.PAUSED:
        campaign.status = SMSCampaign.QUEUED
    else:
        return HttpResponseForbidden(_("Invalid campaign state change."))
    campaign.save(update_fields=["status"])
    log_audit(request, "update", obj=campaign, message=f"SMS campaign {action}")
    messages.success(request, _("Campaign status updated."))
    return redirect("sms_campaign_detail", pk=campaign.pk)


@permission_required("sms.manage")
def sms_templates(request):
    template_id = request.GET.get("edit")
    instance = get_object_or_404(SMSTemplate.objects, pk=template_id) if template_id else None
    form = SMSTemplateForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        template = form.save(commit=False)
        template.school = request.school
        template.save()
        messages.success(request, _("SMS template saved."))
        return redirect("sms_templates")
    return render(request, "communications/templates.html", {
        "form": form, "templates": SMSTemplate.objects.all(), "editing": instance,
    })


@permission_required("sms.manage")
def sms_contacts(request):
    query = request.GET.get("q", "").strip()
    parents = ParentGuardian.objects.order_by("full_name")
    parents_total = parents.count()
    if query:
        parents = parents.filter(Q(full_name__icontains=query) | Q(phone__icontains=query))
    parents = list(parents[:100])
    approved = dict(ParentSMSConsent.objects.filter(parent_id__in=[p.pk for p in parents]).values_list("parent_id", "has_consented"))
    for parent in parents:
        parent.sms_consent_checked = approved.get(parent.pk, False)
        parent.sms_number_valid = bool(normalize_tanzanian_number(parent.phone) or normalize_tanzanian_number(parent.alternative_phone))
    return render(request, "communications/contacts.html", {
        "parents": parents, "query": query, "parents_total": parents_total,
        "development_mode": development_contacts_enabled(),
    })


@require_POST
@permission_required("sms.manage")
def sms_update_consent(request, pk):
    parent = get_object_or_404(ParentGuardian.objects, pk=pk)
    consent = request.POST.get("consent") == "yes"
    source = request.POST.get("source", "").strip()[:160]
    if consent and not source:
        messages.error(request, _("Enter where and when the parent gave SMS consent."))
        return redirect("sms_contacts")
    if consent and not (normalize_tanzanian_number(parent.phone) or normalize_tanzanian_number(parent.alternative_phone)):
        messages.error(request, _("Correct the parent's mobile number before recording consent."))
        return redirect("sms_contacts")
    ParentSMSConsent.objects.update_or_create(
        school=request.school, parent=parent,
        defaults={"has_consented": consent, "source": source if consent else "Revoked by school", "recorded_by": request.user},
    )
    log_audit(request, "update", obj=parent, message=f"Parent SMS consent {'recorded' if consent else 'revoked'}")
    messages.success(request, _("Parent SMS preference updated."))
    return redirect("sms_contacts")


@permission_required("sms.manage")
def sms_settings(request):
    config = configuration_for(request.school)
    if settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE:
        if request.method == "POST":
            messages.warning(request, _("The shared SMS sender is managed centrally by School Link."))
            return redirect("sms_settings")
        return render(request, "communications/settings.html", {
            "config": config, "shared_sender_mode": True,
            "default_sender": settings.SCHOOLLINK_DEFAULT_SMS_SENDER,
        })
    form = SMSSenderRequestForm(request.POST or None, instance=config)
    if request.method == "POST" and form.is_valid():
        previous = config.requested_sender
        form.save()
        if previous != config.requested_sender:
            log_audit(request, "update", message="School requested a new SMS sender ID", obj=config)
        messages.success(request, _("Sender request saved. School Link must approve it before sending."))
        return redirect("sms_settings")
    return render(request, "communications/settings.html", {"config": config, "form": form})


@permission_required("sms.manage")
def sms_automations(request):
    """School-only automation controls. Nothing is submitted to an SMS provider here."""
    get_school_rules(request.school)
    run_date_str = request.POST.get("run_date") if request.method == "POST" else request.GET.get("date")
    try:
        run_date = date.fromisoformat(run_date_str) if run_date_str else timezone.localdate()
    except (ValueError, TypeError):
        messages.error(request, _("Enter a valid date."))
        return redirect("sms_automations")

    posted_form = None
    posted_pk = None
    if request.method == "POST":
        rule = get_object_or_404(SMSAutomationRule.objects, pk=request.POST.get("rule_id"))
        posted_pk = rule.pk
        action = request.POST.get("action")
        if action == "save":
            posted_form = SMSAutomationRuleForm(request.POST, instance=rule, prefix=f"rule-{rule.pk}")
            if posted_form.is_valid():
                posted_form.save()
                log_audit(request, "update", obj=rule, message="School SMS automation rule updated")
                messages.success(request, _("Notification rule saved for this school."))
                return redirect("sms_automations")
        elif action == "queue":
            try:
                plan = queue_automation(request.school, rule, run_date, created_by=request.user)
                if plan["eligible"]:
                    log_audit(request, "create", obj=rule, message=f"Queued school notification preview: {plan['eligible']} parent numbers")
                    messages.success(request, _("Notifications queued. No SMS has been sent."))
                else:
                    messages.info(request, _("No new eligible notifications for this date."))
            except ValidationError as exc:
                messages.error(request, "; ".join(exc.messages))
            return redirect("sms_automations")
        else:
            return HttpResponseForbidden(_("Invalid automation action."))

    rules = []
    for rule in SMSAutomationRule.objects.order_by("event_key"):
        form = posted_form if posted_pk == rule.pk and posted_form is not None else SMSAutomationRuleForm(instance=rule, prefix=f"rule-{rule.pk}")
        try:
            preview = plan_automation(request.school, rule, run_date)
        except ValidationError:
            preview = None
        rules.append({"rule": rule, "form": form, "preview": preview})
    return render(request, "communications/automations.html", {
        "rules": rules, "run_date": run_date.isoformat(),
        "development_mode": is_development_preview(),
    })
