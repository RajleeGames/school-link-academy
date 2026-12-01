"""Opt-in WorldLink background delivery; never execute from a page request."""

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F
from django.utils import timezone

from communications.services import BeemSMSProvider
from schools.models import PlatformNotification
from schools.platform_notifications import notification_content


class Command(BaseCommand):
    help = "Preview or dispatch WorldLink application emails/SMS (live requires explicit opt-in)."

    def add_arguments(self, parser):
        parser.add_argument("--live", action="store_true")
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 200:
            raise CommandError("Limit must be between 1 and 200.")
        queued = PlatformNotification.objects.filter(status=PlatformNotification.QUEUED)
        if not options["live"]:
            self.stdout.write(f"DRY RUN: queued={queued.count()}, next={min(limit, queued.count())}; no messages sent")
            return
        enabled = []
        if settings.SCHOOLLINK_PLATFORM_EMAIL_ENABLED:
            if not settings.DEBUG and ("noreply@schoollink.invalid" in settings.DEFAULT_FROM_EMAIL
                                        or settings.EMAIL_BACKEND.endswith("console.EmailBackend")):
                raise CommandError("Configure a real sender email and backend before live production email.")
            enabled.append(PlatformNotification.EMAIL)
        if settings.SCHOOLLINK_PLATFORM_SMS_LIVE_ENABLED:
            if not (settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED
                    and settings.SCHOOLLINK_BEEM_API_KEY and settings.SCHOOLLINK_BEEM_SECRET_KEY):
                raise CommandError("Beem provider credentials and approved SCHOOLLINK sender required.")
            enabled.append(PlatformNotification.SMS)
        if not enabled:
            raise CommandError("WorldLink email/SMS sending is disabled in server settings.")

        submitted = uncertain = 0
        ids = list(queued.filter(channel__in=enabled).order_by("pk").values_list("pk", flat=True)[:limit])
        for pk in ids:
            claimed = PlatformNotification.objects.filter(
                pk=pk, status=PlatformNotification.QUEUED,
            ).update(status=PlatformNotification.SENDING, attempts=F("attempts") + 1)
            if not claimed:
                continue
            notice = PlatformNotification.objects.select_related(
                "application", "application__linked_administrator",
            ).get(pk=pk)
            try:
                subject, body = notification_content(notice)
                if notice.channel == PlatformNotification.EMAIL:
                    sent = send_mail(subject, body, settings.DEFAULT_FROM_EMAIL,
                                     [notice.destination], fail_silently=False)
                    if sent != 1:
                        raise RuntimeError("Email was not accepted for sending.")
                else:
                    notice.provider_reference = BeemSMSProvider().send(
                        sender=settings.SCHOOLLINK_DEFAULT_SMS_SENDER,
                        phone=notice.destination, body=body, recipient_id=notice.pk,
                    )
                notice.status = PlatformNotification.SUBMITTED
                notice.sent_at = timezone.now()
                submitted += 1
            except Exception:
                # SMTP/Beem can fail after accepting a message.  Do NOT retry
                # automatically until provider delivery has been reconciled.
                notice.status = PlatformNotification.UNKNOWN
                notice.error = "Outcome uncertain; verify delivery before manual retry."
                uncertain += 1
            notice.save(update_fields=["status", "provider_reference", "error", "sent_at"])
        self.stdout.write(f"WorldLink notifications: submitted={submitted}, uncertain={uncertain}; submitted is not proof of delivery")
