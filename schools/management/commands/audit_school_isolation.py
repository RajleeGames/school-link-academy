"""Read-only integrity audit for multi-school ownership and relationships."""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.models import F


class Command(BaseCommand):
    help = "Check school ownership, foreign keys and many-to-many links without changing any records."

    def add_arguments(self, parser):
        parser.add_argument("--strict", action="store_true", help="Exit with an error if any ownership issue is found.")

    def handle(self, *args, **options):
        checked_models = 0
        problems = 0
        school_owned_models = [
            model for model in apps.get_models()
            if hasattr(model, "all_objects")
            and any(field.name == "school" for field in model._meta.fields)
        ]
        required_tables = {model._meta.db_table for model in school_owned_models}
        required_tables.update(
            field.remote_field.through._meta.db_table
            for model in school_owned_models
            for field in model._meta.local_many_to_many
            if any(part.name == "school" for part in field.remote_field.model._meta.fields)
        )
        missing_tables = sorted(required_tables - set(connection.introspection.table_names()))
        if missing_tables:
            names = ", ".join(missing_tables[:5])
            remainder = f" (and {len(missing_tables) - 5} more)" if len(missing_tables) > 5 else ""
            raise CommandError(
                f"School isolation audit cannot run: missing database tables: {names}{remainder}. "
                "Back up the database, apply the project's migrations, and rerun the audit. "
                "No data was changed."
            )
        for model in school_owned_models:
            checked_models += 1
            # Authentication and platform-level audit events can legitimately
            # have no selected school; they are not operational tenant rows.
            unowned = (
                model.all_objects.filter(school_id__isnull=True).count()
                if model._meta.label_lower != "audit.auditlog" else 0
            )
            if unowned:
                problems += unowned
                self.stdout.write(f"UNASSIGNED {model._meta.label}: {unowned}")
            for field in model._meta.fields:
                if not field.is_relation or not field.many_to_one or field.name == "school":
                    continue
                target = field.remote_field.model
                if not any(part.name == "school" for part in target._meta.fields):
                    continue
                mismatch = model.all_objects.filter(**{f"{field.name}__isnull": False}).exclude(
                    school_id=F(f"{field.name}__school_id")
                ).count()
                if mismatch:
                    problems += mismatch
                    self.stdout.write(f"CROSS-SCHOOL FK {model._meta.label}.{field.name}: {mismatch}")
            for field in model._meta.local_many_to_many:
                target = field.remote_field.model
                if not any(part.name == "school" for part in target._meta.fields):
                    continue
                through = field.remote_field.through
                origin = field.m2m_field_name()
                destination = field.m2m_reverse_field_name()
                mismatch = through.objects.exclude(
                    **{f"{origin}__school_id": F(f"{destination}__school_id")}
                ).count()
                if mismatch:
                    problems += mismatch
                    self.stdout.write(f"CROSS-SCHOOL M2M {model._meta.label}.{field.name}: {mismatch}")

        self.stdout.write(f"Inspected {checked_models} school-owned models; {problems} ownership issue(s). No data changed.")
        if problems and options["strict"]:
            raise CommandError("School isolation audit found mismatches. Review these before enabling production tenants.")
