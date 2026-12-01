"""Install the proposed School Link Academy plan catalog safely and idempotently.

The prices are demonstration defaults that WorldLink may edit before launch.
Existing plan rows, school assignments and payment records are NEVER altered.
"""

from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from schools.models import SubscriptionPlan


PROPOSED_PLANS = (
    dict(
        code="starter", name="Starter", monthly_price=Decimal("49000.00"),
        annual_discount_months=2, requires_quote=False,
        student_limit=250, staff_limit=15, branch_limit=1,
        description="Essential administration, fees, attendance, exams and parent portal.",
        includes_parent_sms=False, includes_advanced_reports=False,
        includes_homework=False, includes_library=False, includes_inventory=False,
        includes_hostel=False, includes_transport=False, includes_discipline=False,
        includes_payroll=False, is_active=True,
    ),
    dict(
        code="professional", name="Professional", monthly_price=Decimal("119000.00"),
        annual_discount_months=2, requires_quote=False,
        student_limit=1000, staff_limit=75, branch_limit=2,
        description="School operations, homework, communication, SMS and optional modules.",
        includes_parent_sms=True, includes_advanced_reports=False,
        includes_homework=True, includes_library=True, includes_inventory=True,
        includes_hostel=True, includes_transport=True, includes_discipline=True,
        includes_payroll=False, is_active=True,
    ),
    dict(
        code="enterprise", name="Enterprise", monthly_price=Decimal("0.00"),
        annual_discount_months=0, requires_quote=True,
        student_limit=None, staff_limit=None, branch_limit=None,
        description="Custom quotation for large and multi-campus schools, with priority modules.",
        includes_parent_sms=True, includes_advanced_reports=True,
        includes_homework=True, includes_library=True, includes_inventory=True,
        includes_hostel=True, includes_transport=True, includes_discipline=True,
        includes_payroll=True, is_active=True,
    ),
)


class Command(BaseCommand):
    help = "Preview or add three sample subscription plans without changing existing plans or school data."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Create only missing plans; omit to preview.")

    def handle(self, *args, **options):
        table = SubscriptionPlan._meta.db_table
        if table not in connection.introspection.table_names():
            raise CommandError("Subscription plan table is missing. Back up and run python manage.py migrate first.")
        with connection.cursor() as cursor:
            columns = {column.name for column in connection.introspection.get_table_description(cursor, table)}
        if "requires_quote" not in columns:
            raise CommandError("Phase 12 fields are missing. Back up and run python manage.py migrate first.")

        if not options["apply"]:
            self.stdout.write("Preview only. Use --apply to create missing plans.")
            for proposal in PROPOSED_PLANS:
                plan = SubscriptionPlan(**proposal)
                price = "Request Quotation" if plan.requires_quote else (
                    f"TZS {plan.monthly_price:,.0f} monthly / {plan.annual_price:,.0f} annual"
                )
                present = SubscriptionPlan.objects.filter(code=plan.code).exists()
                self.stdout.write(f"  {plan.name}: {price} — {'already exists; keep unchanged' if present else 'would create'}")
            return

        created_codes = []
        unchanged_codes = []
        with transaction.atomic():
            for proposal in PROPOSED_PLANS:
                code = proposal["code"]
                defaults = {key: value for key, value in proposal.items() if key != "code"}
                _, created = SubscriptionPlan.objects.get_or_create(code=code, defaults=defaults)
                (created_codes if created else unchanged_codes).append(code)

        self.stdout.write(self.style.SUCCESS(
            f"Created {len(created_codes)} plan(s): {', '.join(created_codes) or 'none'}. "
            f"Kept {len(unchanged_codes)} existing plan(s) unchanged: {', '.join(unchanged_codes) or 'none'}."
        ))
        self.stdout.write("No school was enrolled, no subscription payment was created, and no SMS was sent.")
