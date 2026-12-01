from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
        ("schools", "0004_backfill_legacy_school"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="SchoolMembership",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("role", models.CharField(choices=[("admin", "Administrator"), ("head_teacher", "Head Teacher"),
                    ("academic_master", "Academic Master"), ("secretary", "Secretary / Receptionist"),
                    ("cashier", "Cashier"), ("accountant", "Accountant / Bursar"), ("teacher", "Teacher"),
                    ("librarian", "Librarian"), ("hostel_manager", "Hostel Manager"),
                    ("transport_manager", "Transport Manager"), ("stock_keeper", "Stock Keeper"),
                    ("parent", "Parent / Guardian"), ("support_staff", "Support Staff")],
                    default="support_staff", max_length=40)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("school", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="memberships", to="schools.schoolprofile")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                           related_name="school_memberships", to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("school", "user"),
                                                               name="unique_school_membership")]},
        ),
    ]
