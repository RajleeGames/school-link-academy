"""Cron/systemd entrypoint: dry-run unless both --live and server opt-in."""

import json
from urllib.error import HTTPError

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from communications.models import ParentSMSConsent, SMSAutomationEvent, SMSCampaign, SMSRecipient, SchoolSMSConfiguration, SchoolSMSCreditMovement
from communications.services import (BeemSMSProvider, BeemSMSRejected, BEEM_SMS_ERROR_LABELS,
                                     normalize_tanzanian_number, estimated_sms_parts)


class Command(BaseCommand):
    help = "Process at most 500 queued school SMS. Read-only by default; live needs two opt-ins."

    def add_arguments(self, parser):
        parser.add_argument("--school", type=int, required=True, help="Exact SchoolProfile ID")
        parser.add_argument("--campaign", type=int, help="Optional exact campaign ID belonging to this school")
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--live", action="store_true", help="Actually submit to Beem; requires server opt-in")

    def handle(self, *args, **options):
        school_id = options["school"]
        limit = options["limit"]
        if limit < 1 or limit > 500:
            raise CommandError("Limit must be 1–500. Run again for the next unsent batch.")
        queryset = SMSRecipient.all_objects.filter(
            school_id=school_id, campaign__school_id=school_id,
            status=SMSRecipient.QUEUED, campaign__status=SMSCampaign.QUEUED,
        ).order_by("pk")
        campaign_id = options.get("campaign")
        if campaign_id is not None:
            if not SMSCampaign.all_objects.filter(pk=campaign_id, school_id=school_id).exists():
                raise CommandError("Unknown campaign for this school.")
            queryset = queryset.filter(campaign_id=campaign_id)
        if not options["live"]:
            dev_count = queryset.filter(campaign__development_only=True).count()
            self.stdout.write(f"DRY RUN: school={school_id}, queued={queryset.count()}, preview_only={dev_count}, next_batch={min(queryset.count(), limit)}; nothing sent or changed")
            return
        if not settings.SCHOOLLINK_SMS_LIVE_ENABLED:
            raise CommandError("Server has SCHOOLLINK_SMS_LIVE_ENABLED=false; no messages sent.")
        config = SchoolSMSConfiguration.objects.filter(school_id=school_id).first()
        shared_sender = settings.SCHOOLLINK_SHARED_SMS_SENDER_MODE
        if shared_sender:
            if not (config and config.sending_enabled and settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED):
                raise CommandError("School Link shared sender is not approved or this school's SMS is disabled.")
            sender = settings.SCHOOLLINK_DEFAULT_SMS_SENDER
        else:
            if not config or not (
                config.sending_enabled and config.is_sender_approved and config.approved_sender
                and config.approved_sender == config.requested_sender
            ):
                raise CommandError("School sender is not enabled and approved by School Link.")
            sender = config.approved_sender
        # Every school SMS consumes this school's allowance, even when an
        # individual approved sender is used instead of the shared sender.
        if config.available_credits < 1:
            raise CommandError("This school has no School Link SMS credits; top up before dispatch.")
        if not settings.SCHOOLLINK_BEEM_API_KEY or not settings.SCHOOLLINK_BEEM_SECRET_KEY:
            raise CommandError("Beem credentials not configured.")
        from schools.models import SchoolProfile
        if not SchoolProfile.objects.filter(pk=school_id, is_active=True).exists():
            raise CommandError("Unknown/inactive school.")
        # A development campaign must remain preview-only FOREVER, even after
        # someone activates Beem, edits .env or deploys the same database live.
        queryset = queryset.filter(campaign__development_only=False)
        if queryset.exclude(campaign__sender_snapshot__in=["", sender]).exists():
            raise CommandError("A queued campaign has a different approved sender snapshot. Review it first.")
        provider = BeemSMSProvider()
        submitted = skipped = uncertain = rejected = 0
        # Claim each row with a conditional update; never retry an uncertain API outcome.
        for pk in list(queryset.values_list("pk", flat=True)[:limit]):
            with transaction.atomic():
                claimed = SMSRecipient.all_objects.filter(
                    pk=pk, school_id=school_id, status=SMSRecipient.QUEUED,
                    campaign__status=SMSCampaign.QUEUED,
                    campaign__sender_snapshot__in=["", sender],
                ).update(status=SMSRecipient.SENDING, attempts=1)
            if not claimed:
                continue
            recipient = SMSRecipient.all_objects.select_related("campaign").get(pk=pk)
            # Recheck consent at send time: a parent may have opted out since queueing.
            # An automatic notification can combine sibling/guardian events
            # into one SMS for a shared phone. Every represented parent must
            # still consent at dispatch time; one opt-out blocks the whole row.
            event_parents = set(SMSAutomationEvent.all_objects.filter(
                school_id=school_id, recipient_id=recipient.pk,
            ).values_list("parent_id", flat=True))
            if not event_parents:
                event_parents = {recipient.parent_id}
            agreed = set(ParentSMSConsent.all_objects.filter(
                school_id=school_id, parent_id__in=event_parents,
                has_consented=True,
            ).values_list("parent_id", flat=True))
            allowed = agreed == event_parents
            if not allowed or normalize_tanzanian_number(recipient.phone) != recipient.phone:
                recipient.status = SMSRecipient.SKIPPED
                recipient.error = "Consent withdrawn or number invalid."
                skipped += 1
            else:
                estimated_parts = estimated_sms_parts(recipient.body)
                with transaction.atomic():
                    reserved = SchoolSMSConfiguration.objects.filter(
                        pk=config.pk, school_id=school_id, school__is_active=True,
                        sending_enabled=True, is_sender_approved=True,
                        approved_sender=sender, available_credits__gte=estimated_parts,
                    ).update(available_credits=F("available_credits") - estimated_parts)
                    if reserved:
                        SchoolSMSCreditMovement.objects.create(
                            school_id=school_id, amount=-estimated_parts,
                            reason="Estimated SMS segments reserved; reconcile provider charges manually",
                            recipient=recipient,
                        )
                if not reserved:
                    # A full batch cannot draw down another school's balance.
                    recipient.status = SMSRecipient.QUEUED
                    recipient.save(update_fields=["status"])
                    break
                SMSCampaign.all_objects.filter(pk=recipient.campaign_id, sender_snapshot="").update(
                    sender_snapshot=sender,
                )
                try:
                    recipient.provider_reference = provider.send(
                        sender=sender, phone=recipient.phone,
                        body=recipient.body, recipient_id=recipient.pk,
                    )
                    recipient.status = SMSRecipient.SUBMITTED
                    submitted += 1
                except (HTTPError, BeemSMSRejected) as exc:
                    http_status = exc.code if isinstance(exc, HTTPError) else None
                    beem_code = exc.code if isinstance(exc, BeemSMSRejected) else None
                    if isinstance(exc, HTTPError):
                        try:
                            body = json.loads(exc.read(2000).decode("utf-8"))
                            if isinstance(body, dict) and type(body.get("code")) is int:
                                beem_code = body["code"]
                        except (ValueError, UnicodeError, OSError):
                            pass
                    # HTTP 4xx and a valid Beem `successful:false` response
                    # explicitly rejected submission. Refund this school only.
                    definite = isinstance(exc, BeemSMSRejected) or (http_status is not None and 400 <= http_status < 500)
                    if definite:
                        with transaction.atomic():
                            SchoolSMSConfiguration.objects.filter(pk=config.pk, school_id=school_id).update(
                                available_credits=F("available_credits") + estimated_parts,
                            )
                            SchoolSMSCreditMovement.objects.create(
                                school_id=school_id, amount=estimated_parts, recipient=None,
                                reason=f"Refund: Beem rejected campaign SMS (HTTP {http_status or 200})",
                            )
                        recipient.status = SMSRecipient.FAILED
                        reason = BEEM_SMS_ERROR_LABELS.get(beem_code, "Beem rejected SMS submission.")
                        recipient.error = f"{reason} (Beem code {beem_code or 'unknown'}, HTTP {http_status or 200})."
                        rejected += 1
                    else:
                        recipient.status = SMSRecipient.UNKNOWN
                        recipient.error = f"Beem HTTP {http_status}: outcome uncertain. Check Beem before retrying."
                        uncertain += 1
                except Exception:
                    # Failure may have occurred AFTER provider acceptance; do not
                    # automatically resend or log sensitive provider responses.
                    recipient.status = SMSRecipient.UNKNOWN
                    recipient.error = "Submission outcome uncertain. Check provider portal before retrying."
                    uncertain += 1
            recipient.processed_at = timezone.now()
            recipient.save(update_fields=["status", "provider_reference", "error", "processed_at"])
            if not SMSRecipient.all_objects.filter(campaign_id=recipient.campaign_id, status__in=["queued", "sending"]).exists():
                SMSCampaign.all_objects.filter(pk=recipient.campaign_id, status=SMSCampaign.QUEUED).update(status=SMSCampaign.COMPLETED)
        self.stdout.write(f"School {school_id}: submitted={submitted}, rejected={rejected}, skipped={skipped}, uncertain={uncertain}. Provider delivery is NOT confirmed.")
