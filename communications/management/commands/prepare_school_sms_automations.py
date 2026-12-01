"""Run from a scheduler for ONE school. Preview by default, no provider calls."""

from datetime import date

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from communications.automation import get_school_rules, plan_automation, queue_automation
from schools.models import SchoolProfile
from schools.tenancy import school_context


class Command(BaseCommand):
    help = "Preview school absence/fee SMS rules. --queue records them; it NEVER sends SMS."

    def add_arguments(self, parser):
        parser.add_argument("--school", type=int, required=True, help="Explicit SchoolProfile ID")
        parser.add_argument("--date", dest="run_date", default=None, help="YYYY-MM-DD; local date by default")
        parser.add_argument("--queue", action="store_true", help="Save matching notifications as queued records")

    def handle(self, *args, **options):
        school_id = options["school"]
        school = SchoolProfile.objects.filter(pk=school_id, is_active=True).first()
        if not school:
            raise CommandError("The selected school does not exist or is inactive.")
        try:
            run_date = date.fromisoformat(options["run_date"]) if options["run_date"] else timezone.localdate()
        except (ValueError, TypeError) as exc:
            raise CommandError("Use an ISO date such as 2026-11-18.") from exc

        with school_context(school_id):
            rules = get_school_rules(school)
            for rule in rules:
                if not rule.is_enabled:
                    self.stdout.write(f"{rule.event_key}: disabled; skipped")
                    continue
                try:
                    plan = (queue_automation(school, rule, run_date) if options["queue"]
                            else plan_automation(school, rule, run_date))
                except ValidationError as exc:
                    raise CommandError("; ".join(exc.messages)) from exc
                label = "QUEUED" if options["queue"] else "PREVIEW"
                self.stdout.write(
                    f"{label}: school={school_id}, date={run_date}, rule={rule.event_key}, "
                    f"parents={plan['eligible']}, events={plan['events']}, "
                    f"already_queued={plan['already_queued']}, "
                    f"no_consent={plan['not_consented']}, invalid={plan['invalid']}, "
                    f"preview_only={plan['development_only']}; NO SMS SENT"
                )
