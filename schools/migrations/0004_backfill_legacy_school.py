from django.db import migrations


def attach_legacy_records(apps, schema_editor):
    school_model = apps.get_model("schools", "SchoolProfile")
    schools = list(school_model.objects.using(schema_editor.connection.alias).values_list("pk", flat=True)[:2])
    # Ambiguous ownership must never be guessed. The safety middleware blocks multi-school access.
    if len(schools) != 1:
        return
    db = schema_editor.connection.alias
    for model_name in ("SchoolBranch", "SystemSetting"):
        apps.get_model("schools", model_name).objects.using(db).filter(school__isnull=True).update(school_id=schools[0])


class Migration(migrations.Migration):
    dependencies = [("schools", "0003_tenant_foundation")]
    operations = [migrations.RunPython(attach_legacy_records, migrations.RunPython.noop)]
