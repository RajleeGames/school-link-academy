"""Phone-first login aliases, verification and protected contact changes.

This deliberately keeps Django's existing auth.User table and all existing
user IDs intact.  No telephone number is trusted merely because a school has
entered it on a parent, staff, or emergency-contact form.
"""

import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import ContactVerificationChallenge, VerifiedLoginContact


def normalize_phone(value):
    """Canonical Tanzanian mobile number, e.g. 0712345678 -> 255712345678."""
    raw = re.sub(r"[\s().-]", "", (value or "").strip())
    if raw.startswith("+255"):
        raw = raw[1:]
    elif raw.startswith("0"):
        raw = "255" + raw[1:]
    return raw if re.fullmatch(r"255[67]\d{8}", raw) else None


def normalize_contact(kind, value):
    if kind == VerifiedLoginContact.PHONE:
        number = normalize_phone(value)
        if number is None:
            raise ValidationError("Enter a Tanzanian mobile number such as 0712345678.")
        return number
    if kind == VerifiedLoginContact.EMAIL:
        from django.core.validators import validate_email
        address = (value or "").strip().lower()
        validate_email(address)
        return address
    raise ValidationError("Unsupported contact method.")


def resolve_verified_login(identifier):
    """Return the linked user or None; duplicates cannot exist by constraint."""
    value = (identifier or "").strip()
    if "@" in value:
        kind, normalized = VerifiedLoginContact.EMAIL, value.lower()
    else:
        normalized = normalize_phone(value)
        if not normalized:
            return None
        kind = VerifiedLoginContact.PHONE
    contact = VerifiedLoginContact.objects.select_related("user").filter(
        kind=kind, value=normalized, user__is_active=True,
    ).first()
    return contact.user if contact else None


def request_contact_code(*, user, kind, value, password, school_id=None):
    """Reauthentication is required even for an already logged-in user."""
    if not user.has_usable_password() or not user.check_password(password or ""):
        raise ValidationError("Your current password is incorrect.")
    destination = normalize_contact(kind, value)
    claimed = VerifiedLoginContact.objects.filter(kind=kind, value=destination).exclude(user=user)
    if claimed.exists():
        raise ValidationError("This verified login contact belongs to another account.")
    existing = VerifiedLoginContact.objects.filter(user=user, kind=kind, value=destination).exists()
    if existing:
        raise ValidationError("This contact is already verified for your account.")
    if kind == VerifiedLoginContact.EMAIL:
        if not settings.SCHOOLLINK_PLATFORM_EMAIL_ENABLED:
            raise ValidationError("Email verification is not enabled yet. Contact School Link support.")
        # The console backend prints secret codes into process logs. Never
        # permit that (or the placeholder sender) for live accounts.
        if not settings.DEBUG and (
            settings.EMAIL_BACKEND.endswith("console.EmailBackend")
            or "noreply@schoollink.invalid" in settings.DEFAULT_FROM_EMAIL
        ):
            raise ValidationError("Secure email delivery must be configured by School Link first.")
    if kind == VerifiedLoginContact.PHONE and not (
        settings.SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED and settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED
        and settings.SCHOOLLINK_BEEM_API_KEY and settings.SCHOOLLINK_BEEM_SECRET_KEY
    ):
        raise ValidationError("Phone verification is not enabled yet. Contact School Link support.")

    now = timezone.now()
    current = ContactVerificationChallenge.objects.filter(user=user, kind=kind).first()
    if current and current.created_at > now - timedelta(seconds=90) and current.consumed_at is None:
        raise ValidationError("Please wait 90 seconds before requesting another code.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    with transaction.atomic():
        challenge, _ = ContactVerificationChallenge.objects.update_or_create(
            user=user, kind=kind,
            defaults={"destination": destination, "code_hash": make_password(code),
                      "expires_at": now + timedelta(minutes=5), "attempts": 0,
                      "consumed_at": None},
        )
        # update_or_create() on existing rows doesn't refresh auto_now_add.
        ContactVerificationChallenge.objects.filter(pk=challenge.pk).update(created_at=now)

    try:
        if kind == VerifiedLoginContact.EMAIL:
            send_mail(
                "School Link verification code",
                f"Your School Link verification code is {code}. It expires in 5 minutes. "
                "If you did not request this, ignore the message.",
                settings.DEFAULT_FROM_EMAIL, [destination], fail_silently=False,
            )
        else:
            # School-initiated security OTPs are school-billed, too. Never let
            # this identity-wide endpoint bypass a school's zero balance.
            from communications.billing import send_school_activation_sms
            from communications.models import SchoolSMSDispatchLog
            active_school_ids = list(user.school_memberships.filter(
                is_active=True, school__is_active=True,
            ).values_list("school_id", flat=True).distinct())
            if school_id is not None:
                if school_id not in active_school_ids:
                    raise ValidationError("Select an active school before requesting a verification SMS.")
                selected_school_id = school_id
            elif len(active_school_ids) == 1:
                selected_school_id = active_school_ids[0]
            else:
                raise ValidationError("Select an active school before requesting a verification SMS.")
            send_school_activation_sms(
                school_id=selected_school_id, phone=destination,
                body=f"SCHOOLLINK: Your verification code is {code}. Expires in 5 minutes. Do not share it.",
                kind=SchoolSMSDispatchLog.ACCOUNT_SECURITY,
            )
    except Exception as exc:
        ContactVerificationChallenge.objects.filter(pk=challenge.pk).update(consumed_at=timezone.now())
        # Never include provider responses, phone numbers, or codes in an error.
        raise ValidationError("The verification service could not deliver a code. Please try later.") from exc
    return destination


@transaction.atomic
def verify_contact_code(*, user, kind, code):
    now = timezone.now()
    challenge = ContactVerificationChallenge.objects.select_for_update().filter(
        user=user, kind=kind,
    ).first()
    if not challenge or challenge.consumed_at or challenge.expires_at <= now or challenge.attempts >= 5:
        raise ValidationError("Verification expired or unavailable. Request a new code.")
    if not re.fullmatch(r"\d{6}", (code or "").strip()) or not check_password(code, challenge.code_hash):
        challenge.attempts += 1
        challenge.save(update_fields=["attempts"])
        # Return only AFTER the enclosing atomic transaction commits the
        # failed-attempt counter. Raising here would silently roll it back.
        return None

    existing = VerifiedLoginContact.objects.select_for_update().filter(user=user, kind=kind).first()
    old_value = existing.value if existing else ""
    try:
        if existing:
            existing.value = challenge.destination
            existing.verified_at = now
            existing.save(update_fields=["value", "verified_at"])
        else:
            VerifiedLoginContact.objects.create(
                user=user, kind=kind, value=challenge.destination, verified_at=now,
            )
    except IntegrityError as exc:
        raise ValidationError("This contact is already verified by another account.") from exc

    challenge.consumed_at = now
    challenge.save(update_fields=["consumed_at"])
    if kind == VerifiedLoginContact.EMAIL:
        user.email = challenge.destination
        user.save(update_fields=["email"])
    else:
        profile = getattr(user, "account_profile", None)
        if profile:
            profile.phone = "+" + challenge.destination
            profile.save(update_fields=["phone"])
    # Notify the previously verified email (if available) when a login phone changes.
    if kind == VerifiedLoginContact.PHONE and old_value and old_value != challenge.destination:
        old_email = VerifiedLoginContact.objects.filter(
            user=user, kind=VerifiedLoginContact.EMAIL,
        ).values_list("value", flat=True).first()
        if old_email:
            transaction.on_commit(lambda: send_mail(
                "School Link account security alert",
                "The verified login mobile number for your School Link account has changed. "
                "If this was not you, contact School Link support immediately.",
                settings.DEFAULT_FROM_EMAIL, [old_email], fail_silently=True,
            ))
    return challenge.destination
