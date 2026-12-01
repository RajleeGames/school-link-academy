from django.conf import settings
from django.db import migrations


def backfill_memberships(apps, schema_editor):
    db = schema_editor.connection.alias
    schools = list(apps.get_model("schools", "SchoolProfile").objects.using(db).values_list("pk", flat=True)[:2])
    if len(schools) != 1:
        return

    users = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    profiles = apps.get_model("accounts", "UserProfile")
    memberships = apps.get_model("accounts", "SchoolMembership")
    profiles_by_user = {p.user_id: p for p in profiles.objects.using(db).all()}
    for user in users.objects.using(db).all().iterator():
        profile = profiles_by_user.get(user.pk)
        memberships.objects.using(db).get_or_create(
            school_id=schools[0], user_id=user.pk,
            defaults={
                "role": profile.role if profile else ("admin" if user.is_superuser else "support_staff"),
                "is_active": profile.is_active_profile if profile else user.is_active,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_schoolmembership"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.RunPython(backfill_memberships, migrations.RunPython.noop)]
