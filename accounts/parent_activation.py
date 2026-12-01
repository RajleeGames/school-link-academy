"""Opt-in, phone-first parent onboarding. Never trust unverified directory numbers.

WorldLink owns the SMS credentials and sender. A school may prepare a guardian
account but cannot sign in as them, choose their password, or verify their phone.
"""

import hashlib
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from students.models import ParentGuardian
from .identity import normalize_phone
from .models import (ContactVerificationChallenge, SchoolMembership,
                     VerifiedLoginContact)


def activation_available():
    """Five independent checks prevent accidentally sending paid live SMS."""
    return all((
        settings.SCHOOLLINK_PARENT_PHONE_ACTIVATION_ENABLED,
        settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE,
        settings.SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED,
        settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED,
        settings.SCHOOLLINK_BEEM_API_KEY,
        settings.SCHOOLLINK_BEEM_SECRET_KEY,
        settings.SCHOOLLINK_DEFAULT_SMS_SENDER,
    ))


def _pending_parent(number):
    """A pending parent has no password and exactly one authorized guardian link."""
    if not number:
        return None
    parents = list(ParentGuardian.all_objects.select_related("user", "school").filter(
        user__isnull=False, user__is_active=True,
        user__account_profile__role="parent",
        user__account_profile__is_active_profile=True,
        user__account_profile__phone="+" + number,
        school__is_active=True,
    )[:2])
    if len(parents) != 1 or normalize_phone(parents[0].phone) != number:
        return None
    parent = parents[0]
    if parent.user.has_usable_password():
        return None
    if not SchoolMembership.objects.filter(
        user=parent.user, school=parent.school, role="parent", is_active=True,
    ).exists():
        return None
    if VerifiedLoginContact.objects.filter(kind="phone", value=number).exists():
        return None
    return parent


def _allow_attempt(*, name, value, limit, window):
    """Fixed-window counters; production needs a shared atomic cache (Redis)."""
    fingerprint = hashlib.sha256(value.encode("utf-8")).hexdigest()
    key = f"sl:parent-activation:{name}:{fingerprint}"
    if cache.add(key, 1, timeout=window):
        return True
    try:
        return cache.incr(key) <= limit
    except ValueError:
        return False


def send_parent_activation_code(*, phone, remote_address):
    """Returns only a generic result, including when the number is unknown.

    Do not reveal whether a parent exists. Never log or return the code.
    """
    if not activation_available():
        return "unavailable"
    number = normalize_phone(phone)
    # Count invalid and unknown requests too, to discourage number enumeration.
    ip_allowed = _allow_attempt(name="ip-request", value=remote_address[:64] or "unknown",
                                limit=8, window=3600)
    number_allowed = _allow_attempt(name="phone-request", value=number or (phone or "")[:60],
                                    limit=3, window=3600)
    if not ip_allowed or not number_allowed:
        return "accepted"  # indistinguishable from normal request

    parent = _pending_parent(number)
    if parent is None:
        return "accepted"
    now = timezone.now()
    latest = ContactVerificationChallenge.objects.filter(
        user=parent.user, kind=VerifiedLoginContact.PHONE,
    ).first()
    if latest and latest.consumed_at is None and latest.created_at > now - timedelta(seconds=90):
        return "accepted"

    code = f"{secrets.randbelow(1_000_000):06d}"
    with transaction.atomic():
        challenge, _ = ContactVerificationChallenge.objects.update_or_create(
            user=parent.user, kind=VerifiedLoginContact.PHONE,
            defaults={"destination": number, "code_hash": make_password(code),
                      "expires_at": now + timedelta(minutes=5), "attempts": 0,
                      "consumed_at": None},
        )
        ContactVerificationChallenge.objects.filter(pk=challenge.pk).update(created_at=now)
    try:
        from communications.billing import send_school_activation_sms
        send_school_activation_sms(
            school_id=parent.school_id,
            phone=number,
            body=(f"School Link: Your parent activation code is {code}. "
                  "Expires in 5 minutes. Do not share it."),
        )
    except Exception:
        # The provider may have delivered despite a timeout; do not retry.
        ContactVerificationChallenge.objects.filter(pk=challenge.pk).update(
            consumed_at=timezone.now(),
        )
    return "accepted"


def activate_parent_phone(*, phone, code, password, remote_address):
    """Set a parent-selected password only after proving number possession."""
    if not activation_available():
        return "unavailable"
    number = normalize_phone(phone)
    ip_allowed = _allow_attempt(name="ip-verify", value=remote_address[:64] or "unknown",
                                limit=20, window=3600)
    phone_allowed = _allow_attempt(name="phone-verify", value=number or (phone or "")[:60],
                                   limit=12, window=3600)
    if not ip_allowed or not phone_allowed:
        return "invalid"
    parent = _pending_parent(number)
    if parent is None or not re.fullmatch(r"\d{6}", (code or "").strip()):
        return "invalid"
    # Validate against the real account; weak passwords must never be stored.
    try:
        validate_password(password, user=parent.user)
    except ValidationError:
        return "invalid"

    with transaction.atomic():
        challenge = ContactVerificationChallenge.objects.select_for_update().filter(
            user=parent.user, kind=VerifiedLoginContact.PHONE,
        ).first()
        now = timezone.now()
        if (not challenge or challenge.destination != number
                or challenge.consumed_at is not None or challenge.expires_at <= now
                or challenge.attempts >= 5):
            return "invalid"
        if not check_password(code, challenge.code_hash):
            challenge.attempts += 1
            challenge.save(update_fields=["attempts"])
            return "invalid"
        if VerifiedLoginContact.objects.filter(kind="phone", value=number).exists():
            return "invalid"
        VerifiedLoginContact.objects.create(
            user=parent.user, kind="phone", value=number, verified_at=now,
        )
        parent.user.set_password(password)
        parent.user.save(update_fields=["password"])
        challenge.consumed_at = now
        challenge.save(update_fields=["consumed_at"])
    return "activated"
