"""Authenticated, server-to-server intake from the separate School Link website.

Never expose the shared secret to a browser. Receiving an application does not
create a school, a user, a subscription, or any access to student data.
"""

import hashlib
import hmac
import json
import time

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import PublicSchoolApplicationForm
from .platform_notifications import queue_application_notifications


@csrf_exempt
@require_POST
def website_school_application(request):
    secret = settings.SCHOOLLINK_WEBSITE_INTAKE_SECRET
    if not (settings.SCHOOLLINK_PUBLIC_SCHOOL_APPLICATIONS_ENABLED and secret):
        return JsonResponse({"ok": False, "message": "School registration is unavailable."}, status=503)

    # Reject large bodies before Django even reads them into memory.
    try:
        declared_length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return JsonResponse({"ok": False}, status=400)
    if declared_length > 4096:
        return JsonResponse({"ok": False, "message": "Application too large."}, status=413)
    # Fail closed, without processing arbitrarily large or malformed payloads.
    if len(request.body) > 4096:
        return JsonResponse({"ok": False, "message": "Application too large."}, status=413)
    stamp = request.headers.get("X-SchoolLink-Timestamp", "")
    signature = request.headers.get("X-SchoolLink-Signature", "")
    if not stamp.isascii() or not stamp.isdecimal() or len(stamp) > 12:
        return JsonResponse({"ok": False}, status=403)
    if abs(time.time() - int(stamp)) > 300:
        return JsonResponse({"ok": False}, status=403)
    payload = stamp.encode("ascii") + b"." + request.body
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return JsonResponse({"ok": False}, status=403)

    if request.content_type != "application/json":
        return JsonResponse({"ok": False}, status=415)
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False}, status=400)
    if not isinstance(data, dict) or any(not isinstance(v, (str, int, type(None))) for v in data.values()):
        return JsonResponse({"ok": False}, status=400)

    allowed_fields = set(PublicSchoolApplicationForm.Meta.fields)
    form = PublicSchoolApplicationForm({key: value for key, value in data.items() if key in allowed_fields})
    if not form.is_valid():
        return JsonResponse({"ok": False, "errors": form.errors.get_json_data()}, status=422)
    with transaction.atomic():
        application = form.save()
        queue_application_notifications(application, "received")
    return JsonResponse({"ok": True}, status=201)
