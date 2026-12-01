"""Auditable, per-school SMS preparation and conservative Beem transport."""

import base64
import json
import re
import urllib.error
import urllib.request

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch

from students.models import ParentGuardian, Student
from .models import ParentSMSConsent, SMSRecipient


SENDER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ]{1,9}[A-Za-z0-9]$")
TAGS = ("name", "student", "class", "school")


# Use only these fixed labels in school-facing reports. Never record the
# raw provider response, API credentials, or full recipient phone numbers.
BEEM_SMS_ERROR_LABELS = {
    101: "Invalid recipient phone number.",
    102: "Beem provider wallet has insufficient credit.",
    104: "Beem reports missing request parameters.",
    109: "Beem rejected empty or invalid message text.",
    110: "Beem rejected unsupported message characters.",
    111: "The sender name is not active for this Beem account.",
    113: "Beem rejected the SMS request format.",
    115: "Beem reports a missing phone number.",
    116: "Beem rejected the message reference.",
    118: "Beem reports invalid message encoding.",
    120: "Beem authentication failed. Contact School Link support.",
    121: "Beem rejected the sender name format.",
}


class BeemSMSRejected(Exception):
    """An explicit provider refusal, not an ambiguous network failure."""

    def __init__(self, code=None):
        self.code = code if type(code) is int else None
        super().__init__(BEEM_SMS_ERROR_LABELS.get(self.code, "Beem rejected SMS submission."))


def valid_sender_name(value):
    return bool(SENDER_NAME.fullmatch(value))


def normalize_tanzanian_number(raw):
    """Normalize local and +255 numbers; reject unknown/international formats."""
    value = re.sub(r"[\s().-]", "", (raw or ""))
    if value.startswith("+255"):
        value = value[1:]
    elif value.startswith("0"):
        value = "255" + value[1:]
    if not re.fullmatch(r"255[67]\d{8}", value):
        return None
    return value


def estimated_sms_parts(body):
    """Conservative SMS segment estimate for per-school quota reservations.

    Beem/operator billing is authoritative; this cannot determine the final
    provider charge. Non-ASCII is budgeted at UCS-2 lengths, ASCII at GSM-like
    lengths, with extended characters conservatively counted as two units.
    """
    if not body:
        return 0
    if not body.isascii():
        units = len(body)
        return 1 if units <= 70 else (units + 66) // 67
    units = sum(2 if char in "^{}\\[~]|" else 1 for char in body)
    return 1 if units <= 160 else (units + 152) // 153


def validate_sms_body(body, allowed_tags=TAGS):
    if not body.strip():
        raise ValidationError("Write an SMS message before continuing.")
    if len(body) > 480:
        raise ValidationError("SMS message must be 480 characters or fewer.")
    supplied_tags = re.findall(r"{{\s*([^{}]+?)\s*}}", body)
    invalid = [tag for tag in supplied_tags if tag not in allowed_tags]
    if invalid or body.count("{{") != len(supplied_tags) or body.count("}}") != len(supplied_tags):
        raise ValidationError("One or more SMS template placeholders are not supported.")


def personalized_message(body, *, parent, student, school):
    values = {
        "name": parent.full_name,
        "student": student.full_name if student else "",
        "class": student.class_level.name if student else "",
        "school": school.name,
    }
    return re.sub(r"{{\s*(name|student|class|school)\s*}}", lambda match: str(values[match.group(1)]), body)


def prefix_school_sms(body, school):
    """Give new outgoing school SMS a recognizable heading, exactly once.

    Applied when freezing the recipient body, not inside the Beem transport, so
    quota estimation, previews, and submitted payloads always agree.
    """
    school_name = (school.name or "").strip()
    message = (body or "").strip()
    if not school_name or not message:
        return message
    first_line = message.splitlines()[0].strip()
    if first_line.casefold() == school_name.casefold():
        return message
    return f"{school_name}\n{message}"


def plan_recipients(*, school, audience="all", class_level=None, body="", include_unconsented=False):
    """Read-only audience preview. A development-only caller may inspect all contacts.

    `include_unconsented` never marks a parent as having consented. The campaign
    must remain permanently development-only and cannot be submitted live.
    """
    validate_sms_body(body)
    if audience not in ("contacts", "all", "class"):
        raise ValidationError("Unknown audience.")
    if audience == "class":
        if class_level is None or class_level.school_id != school.pk:
            raise ValidationError("Choose a class belonging to this school.")

    if audience == "contacts":
        # Include the complete existing school's parent directory, including
        # guardians who have not yet been linked to an admitted student.
        students_for_parent = Student.all_objects.filter(school_id=school.pk).select_related("class_level").order_by("pk")
        parents = ParentGuardian.all_objects.filter(school_id=school.pk).prefetch_related(
            Prefetch("students", queryset=students_for_parent, to_attr="sms_related_students"),
        ).order_by("pk")
        candidates = ((parent, next(
            (student for student in parent.sms_related_students if student.status == "active"),
            parent.sms_related_students[0] if parent.sms_related_students else None,
        )) for parent in parents.iterator(chunk_size=500))
    else:
        students = (Student.all_objects.filter(school_id=school.pk, status="active")
                    .select_related("parent_guardian", "class_level").order_by("pk"))
        if audience == "class":
            students = students.filter(class_level_id=class_level.pk)
        candidates = ((student.parent_guardian, student) for student in students.iterator(chunk_size=500))
    consented = set(ParentSMSConsent.all_objects.filter(
        school_id=school.pk, has_consented=True,
    ).values_list("parent_id", flat=True))
    recipients = []
    seen = set()
    excluded_no_consent = excluded_invalid = excluded_duplicate = excluded_too_long = unconsented_included = 0
    for parent, student in candidates:
        if parent.school_id != school.pk:
            continue
        if parent.pk not in consented:
            if not include_unconsented:
                excluded_no_consent += 1
                continue
            unconsented_included += 1
        phone = normalize_tanzanian_number(parent.phone) or normalize_tanzanian_number(parent.alternative_phone)
        if not phone:
            excluded_invalid += 1
            continue
        if phone in seen:
            excluded_duplicate += 1
            continue
        seen.add(phone)
        message = prefix_school_sms(
            personalized_message(body, parent=parent, student=student, school=school), school,
        )
        if len(message) > 480:
            excluded_too_long += 1
            continue
        recipients.append({"phone": phone, "parent": parent, "student": student,
                           "body": message})
    return {
        "recipients": recipients,
        "eligible": len(recipients),
        "no_consent": excluded_no_consent,
        "unconsented_included": unconsented_included,
        "invalid": excluded_invalid,
        "too_long": excluded_too_long,
        "duplicates": excluded_duplicate,
    }


@transaction.atomic
def queue_campaign(campaign):
    """Freeze recipients at queue time, with one number per campaign."""
    from .models import SMSCampaign

    locked = SMSCampaign.all_objects.select_for_update().get(pk=campaign.pk, school_id=campaign.school_id)
    if locked.status != SMSCampaign.DRAFT or SMSRecipient.all_objects.filter(campaign=locked).exists():
        raise ValidationError("Campaign has already been queued.")
    plan = plan_recipients(
        school=locked.school, audience=locked.audience,
        class_level=locked.class_level, body=locked.body,
        include_unconsented=locked.development_only,
    )
    if not plan["eligible"]:
        raise ValidationError("No eligible parents. Record consent and check phone numbers first.")
    recipients = [SMSRecipient(
        school_id=locked.school_id, campaign=locked,
        parent=item["parent"], student=item["student"],
        phone=item["phone"], body=item["body"],
    ) for item in plan["recipients"]]
    # Every row comes from this school's validated Student+Parent+Consent queryset;
    # controlled bulk insert avoids thousands of model-save queries for large schools.
    SMSRecipient.all_objects.bulk_create(recipients, batch_size=500)
    from django.utils import timezone
    locked.status = SMSCampaign.QUEUED
    locked.queued_at = timezone.now()
    locked.save(update_fields=["status", "queued_at"])
    return plan


class BeemSMSProvider:
    """One recipient per API call allows personalized bodies and clear audit trails."""

    URL = "https://apisms.beem.africa/v1/send"

    def send(self, *, sender, phone, body, recipient_id):
        key = settings.SCHOOLLINK_BEEM_API_KEY
        secret = settings.SCHOOLLINK_BEEM_SECRET_KEY
        if not key or not secret:
            raise RuntimeError("Beem API credentials are not configured.")
        auth = base64.b64encode(f"{key}:{secret}".encode()).decode()
        payload = {
            "source_addr": sender,
            "encoding": 0,
            "schedule_time": "",
            "message": body,
            "recipients": [{"recipient_id": recipient_id, "dest_addr": phone}],
        }
        req = urllib.request.Request(
            self.URL, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
        )
        # urllib uses normal TLS certificate verification. A network error after
        # submission creates an UNKNOWN state, never an automatic resend.
        with urllib.request.urlopen(req, timeout=20) as response:
            data = json.loads(response.read(100_000).decode("utf-8"))
            if not isinstance(data, dict):
                raise RuntimeError("Unexpected provider response.")
            # Beem's SMS API documents successful=true, code=100, valid>=1.
            # HTTP 200 by itself does not establish that an SMS was accepted.
            if (data.get("successful") is not True or data.get("code") != 100
                    or not isinstance(data.get("valid"), int) or data["valid"] < 1):
                raise BeemSMSRejected(data.get("code"))
            reference = str(data.get("request_id") or "")[:160]
            if not reference:
                # Without Beem's request_id, checking delivery is impossible.
                raise RuntimeError("Provider accepted without a traceable request reference.")
            return reference
