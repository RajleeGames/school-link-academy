"""Per-school notification previews and idempotent queueing (no API submissions)."""

from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from attendance.models import StudentAttendance
from exams.models import ExamResult
from fees.models import FeePayment, StudentInvoice
from schools.models import SchoolProfile

from .models import (
    ParentSMSConsent, SMSAutomationEvent, SMSAutomationRule, SMSCampaign,
    SMSRecipient,
)
from .services import normalize_tanzanian_number, personalized_message, prefix_school_sms, validate_sms_body


AUTOMATION_TAGS = ("name", "student", "class", "school", "date", "invoice", "balance", "exam")
DEFAULT_MESSAGES = {
    SMSAutomationRule.ABSENT: (
        "Dear {{name}}, {{student}} was marked absent on {{date}} at {{school}}. "
        "Please contact the school if you need assistance."
    ),
    SMSAutomationRule.FEE_DUE: (
        "Dear {{name}}, the balance of TZS {{balance}} on invoice {{invoice}} "
        "for {{student}} is due on {{date}}. {{school}}"
    ),
    SMSAutomationRule.RESULT_PUBLISHED: (
        "Dear {{name}}, examination results for {{student}} in {{exam}} are "
        "now published by {{school}}. Sign in to the parent portal to view them."
    ),
}


def get_school_rules(school):
    """Create disabled defaults; never import another school's rules."""
    rules = []
    for event_key, _ in SMSAutomationRule.EVENT_CHOICES:
        rule, _ = SMSAutomationRule.objects.get_or_create(
            school=school, event_key=event_key,
            defaults={"body": DEFAULT_MESSAGES[event_key], "is_enabled": False},
        )
        rules.append(rule)
    return rules


def is_development_preview():
    return bool(settings.DEBUG and settings.SCHOOLLINK_SMS_DEVELOPMENT_MODE
                and not settings.SCHOOLLINK_SMS_LIVE_ENABLED)


def _messages_for_event(school, rule, run_date):
    """Source objects must all belong to the requested school at every FK hop."""
    if rule.event_key == SMSAutomationRule.ABSENT:
        records = StudentAttendance.all_objects.filter(
            school_id=school.pk, date=run_date, status="absent",
            student__school_id=school.pk, student__status="active",
            student__parent_guardian__school_id=school.pk,
            student__class_level__school_id=school.pk,
        ).select_related("student__parent_guardian", "student__class_level").order_by("pk")
        for record in records.iterator(chunk_size=300):
            student = record.student
            yield record.pk, student, {
                "date": record.date.strftime("%d/%m/%Y"), "invoice": "", "balance": "",
            }
    elif rule.event_key == SMSAutomationRule.FEE_DUE:
        due_date = run_date + timedelta(days=rule.days_before_due)
        invoices = StudentInvoice.all_objects.filter(
            school_id=school.pk, due_date=due_date,
            status__in=("unpaid", "partial"),
            student__school_id=school.pk, student__status="active",
            student__parent_guardian__school_id=school.pk,
            student__class_level__school_id=school.pk,
        ).select_related("student__parent_guardian", "student__class_level").order_by("pk")
        for invoice in invoices.iterator(chunk_size=300):
            paid = FeePayment.all_objects.filter(
                school_id=school.pk, invoice_id=invoice.pk, status="confirmed",
            ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
            balance = max(Decimal("0"), invoice.payable_amount - paid)
            if balance <= 0:
                continue
            yield invoice.pk, invoice.student, {
                "date": due_date.strftime("%d/%m/%Y"),
                "invoice": invoice.invoice_number, "balance": f"{balance:,.0f}",
            }
    elif rule.event_key == SMSAutomationRule.RESULT_PUBLISHED:
        # Notification is possible only after the exam has explicitly moved to
        # Published; draft/open/closed marks are never disclosed over SMS.
        # First result ID is a stable event key per (exam, student), preventing
        # one SMS per subject and avoiding repeated queueing on later runs.
        results = ExamResult.all_objects.filter(
            school_id=school.pk, exam__school_id=school.pk,
            exam__status="published", exam__is_active=True,
            exam__published_at__date=run_date,
            student__school_id=school.pk, student__status="active",
            student__parent_guardian__school_id=school.pk,
            student__class_level__school_id=school.pk,
        ).select_related(
            "student__parent_guardian", "student__class_level", "exam",
        ).order_by("exam_id", "student_id", "pk")
        seen = set()
        for result in results.iterator(chunk_size=300):
            key = (result.exam_id, result.student_id)
            if key in seen:
                continue
            seen.add(key)
            yield result.pk, result.student, {
                "date": run_date.strftime("%d/%m/%Y"), "invoice": "", "balance": "",
                "exam": result.exam.name,
            }
    else:
        raise ValidationError("Unknown SMS automation event type.")


def plan_automation(school, rule, run_date):
    """Preview school-owned events; no DB writes, provider calls, or consent changes."""
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        raise ValidationError("A valid calendar date is required.")
    if rule.school_id != school.pk or rule.event_key not in DEFAULT_MESSAGES:
        raise ValidationError("This automation does not belong to the selected school.")
    validate_sms_body(rule.body, allowed_tags=AUTOMATION_TAGS)

    preview_only = is_development_preview()
    consented = set(ParentSMSConsent.all_objects.filter(
        school_id=school.pk, has_consented=True,
        parent__school_id=school.pk,
    ).values_list("parent_id", flat=True))
    already_queued = set(SMSAutomationEvent.all_objects.filter(
        school_id=school.pk, rule_id=rule.pk,
    ).values_list("source_id", "parent_id"))

    grouped = OrderedDict()
    counters = {"not_consented": 0, "invalid": 0, "already_queued": 0,
                "same_number": 0, "too_long": 0}
    for source_id, student, extra in _messages_for_event(school, rule, run_date):
        parent = student.parent_guardian
        if parent.school_id != school.pk or (source_id, parent.pk) in already_queued:
            counters["already_queued"] += 1
            continue
        if parent.pk not in consented and not preview_only:
            counters["not_consented"] += 1
            continue
        phone = normalize_tanzanian_number(parent.phone) or normalize_tanzanian_number(parent.alternative_phone)
        if not phone:
            counters["invalid"] += 1
            continue
        body = personalized_message(rule.body, parent=parent, student=student, school=school)
        body = re.sub(r"{{\s*(date|invoice|balance|exam)\s*}}", lambda match: extra.get(match.group(1), ""), body)
        if len(prefix_school_sms(body, school)) > 480:
            counters["too_long"] += 1
            continue
        if phone in grouped:
            new_body = grouped[phone]["body"] + "\n" + body
            if len(prefix_school_sms(new_body, school)) > 480:
                counters["too_long"] += 1
                continue
            grouped[phone]["body"] = new_body
            grouped[phone]["sources"].append((source_id, parent, student))
            counters["same_number"] += 1
        else:
            grouped[phone] = {
                "phone": phone, "parent": parent, "student": student,
                "body": body, "sources": [(source_id, parent, student)],
            }

    for item in grouped.values():
        item["body"] = prefix_school_sms(item["body"], school)

    return {"recipients": list(grouped.values()), "eligible": len(grouped),
            "events": sum(len(row["sources"]) for row in grouped.values()),
            "development_only": preview_only, **counters}


@transaction.atomic
def queue_automation(school, rule, run_date, *, created_by=None):
    """Create one campaign/day/rule; no network access, even in live mode."""
    locked_rule = SMSAutomationRule.all_objects.select_for_update().get(pk=rule.pk, school_id=school.pk)
    if not locked_rule.is_enabled:
        raise ValidationError("Enable this school's SMS automation before queueing.")
    if not SchoolProfile.objects.filter(pk=school.pk, is_active=True).exists():
        raise ValidationError("The school is not active.")
    plan = plan_automation(school, locked_rule, run_date)
    if not plan["eligible"]:
        return plan
    campaign, created = SMSCampaign.all_objects.get_or_create(
        school_id=school.pk, automation_rule=locked_rule, automation_date=run_date,
        defaults={
            "name": f"{locked_rule.get_event_key_display()} · {run_date:%d/%m/%Y}",
            "body": locked_rule.body, "audience": "automatic",
            "development_only": plan["development_only"],
            "created_by": created_by, "status": SMSCampaign.QUEUED,
            "queued_at": timezone.now(),
        },
    )
    if not created and (campaign.development_only != plan["development_only"]
                        or campaign.status != SMSCampaign.QUEUED):
        raise ValidationError("This automation batch is no longer editable. Review its status first.")

    for group in plan["recipients"]:
        recipient = SMSRecipient.all_objects.filter(
            school_id=school.pk, campaign=campaign, phone=group["phone"],
        ).first()
        if recipient is None:
            recipient = SMSRecipient(
                school=school, campaign=campaign, parent=group["parent"],
                student=group["student"], phone=group["phone"], body=group["body"],
            )
            recipient.save()
        else:
            if recipient.status != SMSRecipient.QUEUED or len(recipient.body + "\n" + group["body"]) > 480:
                # Avoid mutating submitted or in-flight messages.
                continue
            recipient.body += "\n" + group["body"]
            recipient.save(update_fields=["body"])
        for source_id, parent, student in group["sources"]:
            SMSAutomationEvent(
                school=school, rule=locked_rule, source_id=source_id,
                parent=parent, student=student, campaign=campaign,
                recipient=recipient,
            ).save()
    return plan
