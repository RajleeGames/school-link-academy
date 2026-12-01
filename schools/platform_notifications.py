"""Private WorldLink application notification queue.

Never expose Beem credentials to a school.  No notification is sent from a
web request; the opt-in background command owns actual delivery.
"""

from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ImproperlyConfigured
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from communications.services import normalize_tanzanian_number
from .models import PlatformNotification, SchoolApplication


def queue_application_notifications(application, event):
    if event not in {PlatformNotification.RECEIVED, PlatformNotification.APPROVED,
                     PlatformNotification.DECLINED}:
        raise ValueError("Unknown platform notification event")
    for channel, destination in (
        (PlatformNotification.EMAIL, (application.contact_email or "").strip().lower()),
        (PlatformNotification.SMS, normalize_tanzanian_number(application.contact_phone) or ""),
    ):
        if destination:
            PlatformNotification.objects.get_or_create(
                application=application, event=event, channel=channel,
                defaults={"destination": destination},
            )


def _invitation_link(application):
    user = application.linked_administrator
    if not user or user.has_usable_password():
        return ""
    base = settings.SCHOOLLINK_ACADEMY_PUBLIC_BASE_URL
    parsed = urlparse(base)
    if parsed.scheme != "https" and not (
        settings.DEBUG and parsed.scheme == "http"
        and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ImproperlyConfigured("Configure a trusted HTTPS Academy public URL for invitation emails.")
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    return base + reverse("school_admin_invite", args=[uid, token])


def notification_content(notice):
    """Produce short SMS and informative email without persisting invite tokens."""
    application = notice.application
    school = application.school_name
    name = application.contact_name
    if notice.event == PlatformNotification.RECEIVED:
        subject = f"School Link: Application received — {school}"
        content = (f"Hello {name},\n\nWe have received the application for {school}. "
                   "School Link will verify your school's details before any administrator access is created.\n\n"
                   "School Link Academy")
        sms = f"SCHOOLLINK: Application received for {school}. School Link will review it before account activation."
    elif notice.event == PlatformNotification.DECLINED:
        subject = f"School Link: Application update — {school}"
        content = (f"Hello {name},\n\nThe application for {school} was not approved. "
                   "Please contact School Link support if you need clarification.\n\nSchool Link Academy")
        sms = f"SCHOOLLINK: Application update for {school}. Contact School Link support for details."
    elif notice.event == PlatformNotification.APPROVED:
        subject = f"School Link: School approved — {school}"
        content = (f"Hello {name},\n\nSchool Link has approved {school}.\n")
        link = _invitation_link(application) if notice.channel == PlatformNotification.EMAIL else ""
        if link:
            content += ("\nOpen your private administrator account setup link:\n"
                        f"{link}\n\nThe link expires in seven days and is invalidated when you set your password. "
                        "Never share it with anyone.\n")
            content += f"\nYour account username (until you verify a phone/email login) is: {application.linked_administrator.username}\n"
        else:
            content += "\nContact School Link for your secure account setup instructions.\n"
        content += "\nSchool Link Academy"
        sms = f"SCHOOLLINK: {school} has been approved. Check your registered email for secure account setup."
    else:
        raise ValueError("Invalid notification event")
    return subject, (sms if notice.channel == PlatformNotification.SMS else content)
