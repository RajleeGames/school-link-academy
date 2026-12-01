import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("communications", "0005_schoolsmsconfiguration_available_credits_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="SchoolSMSDispatchLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(default="parent_activation", max_length=32)),
                ("status", models.CharField(choices=[
                    ("pending", "Pending"), ("submitted", "Submitted"),
                    ("rejected", "Rejected"), ("unknown", "Unknown"),
                    ("blocked", "Blocked"),
                ], default="pending", max_length=12)),
                ("phone_last4", models.CharField(blank=True, max_length=4)),
                ("estimated_credits", models.PositiveIntegerField(default=0)),
                ("provider_reference", models.CharField(blank=True, max_length=160)),
                ("error_code", models.CharField(blank=True, max_length=32)),
                ("error_summary", models.CharField(blank=True, max_length=160)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("movement", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                   to="communications.schoolsmscreditmovement")),
                ("school", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="sms_dispatch_logs", to="schools.schoolprofile")),
            ],
            options={
                "ordering": ["-created_at", "-pk"],
                "indexes": [models.Index(fields=["school", "-created_at"], name="sl_sms_school_date_idx")],
            },
        ),
    ]
