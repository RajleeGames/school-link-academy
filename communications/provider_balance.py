"""Optional read-only Beem wallet check for School Link platform admins.

Provider balances may be monetary or vendor credits. They must never be
presented as equivalent to the internal per-school SMS segment allowances.
"""

import base64
import json
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.cache import cache


def _balance_value(payload):
    if isinstance(payload, dict):
        for key, item in payload.items():
            if str(key).lower() in {
                "credit_balance", "sms_balance", "balance", "credits", "available_balance"
            }:
                try:
                    return Decimal(str(item))
                except (TypeError, ValueError, InvalidOperation):
                    pass
        for item in payload.values():
            found = _balance_value(item)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _balance_value(item)
            if found is not None:
                return found
    return None


def provider_wallet_balance(*, refresh=False):
    """Only call from a verified platform-admin view; never expose API details."""
    cache_key = "schoollink_beem_wallet_admin_only"
    cached = cache.get(cache_key)
    if cached is not None and not refresh:
        return cached
    if not refresh:
        return {"state": "not_checked", "value": None}

    result = {"state": "unavailable", "value": None}
    key = settings.SCHOOLLINK_BEEM_API_KEY
    secret = settings.SCHOOLLINK_BEEM_SECRET_KEY
    if not key or not secret:
        return result

    token = base64.b64encode(f"{key}:{secret}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(
        "https://apisms.beem.africa/public/v1/vendors/balance",
        headers={
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "User-Agent": "SchoolLink-SMS-Admin/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            payload = json.loads(response.read(20_000).decode("utf-8"))
        value = _balance_value(payload)
        result = {"state": "connected" if value is None else "available", "value": value}
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError,
            ValueError, TypeError, json.JSONDecodeError):
        pass

    cache.set(cache_key, result, timeout=60)
    return result
