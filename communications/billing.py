"""School Link's fail-closed school SMS allowance and private submission log.

This service is for school-triggered identity messages. Campaign messages have
their own SMSRecipient/SchoolSMSCreditMovement reservations in the live worker.
The two paths share one school balance. Provider acceptance is not delivery.
"""

from uuid import uuid4
from urllib.error import HTTPError

from django.conf import settings
from django.db import transaction
from django.db.models import F

from schools.models import SchoolProfile

from .models import SchoolSMSConfiguration, SchoolSMSCreditMovement, SchoolSMSDispatchLog
from .services import BeemSMSProvider, BeemSMSRejected, estimated_sms_parts, prefix_school_sms


class SchoolSMSUnavailable(Exception):
    """Never show this detail in a public parent-activation response."""


def send_school_activation_sms(*, school_id, phone, body, kind=SchoolSMSDispatchLog.PARENT_ACTIVATION):
    """Reserve estimated credits before a single live send; never auto-retry.

    Every reservation is recorded in the immutable credit movement ledger.
    Only an unambiguous provider HTTP 4xx rejection reverses that reservation;
    uncertain outcomes remain charged for manual reconciliation.
    """
    if not all((
        settings.SCHOOLLINK_SMS_LIVE_ENABLED,
        settings.SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED,
        settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE,
        settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED,
        settings.SCHOOLLINK_BEEM_API_KEY,
        settings.SCHOOLLINK_BEEM_SECRET_KEY,
    )):
        raise SchoolSMSUnavailable("SMS service is not enabled.")

    sender = settings.SCHOOLLINK_DEFAULT_SMS_SENDER
    if kind not in (SchoolSMSDispatchLog.PARENT_ACTIVATION, SchoolSMSDispatchLog.ACCOUNT_SECURITY):
        raise SchoolSMSUnavailable("Unsupported SMS verification type.")
    school = SchoolProfile.objects.filter(pk=school_id, is_active=True).only("name").first()
    if school is None:
        raise SchoolSMSUnavailable("School account is unavailable.")
    body = prefix_school_sms(body, school)
    units = estimated_sms_parts(body)
    if units < 1:
        raise SchoolSMSUnavailable("Empty SMS message.")

    with transaction.atomic():
        reserved = SchoolSMSConfiguration.objects.filter(
            school_id=school_id, school__is_active=True,
            sending_enabled=True, is_sender_approved=True,
            approved_sender=sender, available_credits__gte=units,
        ).update(available_credits=F("available_credits") - units)
        if not reserved:
            config = SchoolSMSConfiguration.objects.filter(school_id=school_id).first()
            exhausted = bool(config and config.available_credits < units)
            SchoolSMSDispatchLog.objects.create(
                school_id=school_id, kind=kind,
                status=SchoolSMSDispatchLog.STATUS_BLOCKED,
                phone_last4=phone[-4:], estimated_credits=0,
                error_code="NO_CREDITS" if exhausted else "SENDING_DISABLED",
                error_summary="School SMS balance exhausted." if exhausted else "School SMS sending is disabled.",
            )
        else:
            movement = SchoolSMSCreditMovement.objects.create(
                school_id=school_id, amount=-units, reference=uuid4().hex,
                reason="School Link identity verification SMS reservation",
            )
            event = SchoolSMSDispatchLog.objects.create(
                school_id=school_id, kind=kind,
                status=SchoolSMSDispatchLog.STATUS_PENDING,
                phone_last4=phone[-4:], estimated_credits=units,
                movement=movement,
            )

    if not reserved:
        raise SchoolSMSUnavailable("School SMS unavailable or credit balance exhausted.")

    try:
        reference = BeemSMSProvider().send(
            sender=sender, phone=phone, body=body, recipient_id=event.pk,
        )
    except (HTTPError, BeemSMSRejected) as exc:
        # A rejected request is not billable. A 5xx response may be ambiguous;
        # never refund or retry it automatically.
        definite_rejection = isinstance(exc, BeemSMSRejected) or (
            isinstance(exc, HTTPError) and 400 <= exc.code < 500
        )
        status_label = f"HTTP_{exc.code}" if isinstance(exc, HTTPError) else f"BEEM_{exc.code or 'REJECTED'}"
        with transaction.atomic():
            event = SchoolSMSDispatchLog.objects.select_for_update().get(pk=event.pk)
            if definite_rejection:
                SchoolSMSConfiguration.objects.filter(school_id=school_id).update(
                    available_credits=F("available_credits") + units,
                )
                SchoolSMSCreditMovement.objects.create(
                    school_id=school_id, amount=units, reference=uuid4().hex,
                    reason=f"Reversal: provider rejected SMS ({status_label})",
                )
                event.status = SchoolSMSDispatchLog.STATUS_REJECTED
            else:
                event.status = SchoolSMSDispatchLog.STATUS_UNKNOWN
            event.error_code = status_label
            event.error_summary = (
                "Provider rejected the submission." if definite_rejection
                else "Provider outcome uncertain; check delivery report."
            )
            event.save(update_fields=["status", "error_code", "error_summary"])
        raise
    except Exception:
        SchoolSMSDispatchLog.objects.filter(pk=event.pk).update(
            status=SchoolSMSDispatchLog.STATUS_UNKNOWN,
            error_code="UNCONFIRMED",
            error_summary="Provider outcome uncertain; check delivery report before retrying.",
        )
        raise

    SchoolSMSDispatchLog.objects.filter(pk=event.pk).update(
        status=SchoolSMSDispatchLog.STATUS_SUBMITTED,
        provider_reference=reference,
    )
    return reference
