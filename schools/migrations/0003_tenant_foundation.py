from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("schools", "0002_schoolbranch_systemsetting")]

    operations = [
        migrations.AddField(
            model_name="schoolbranch", name="school",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="branches", to="schools.schoolprofile"),
        ),
        migrations.AddField(
            model_name="systemsetting", name="school",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="system_settings", to="schools.schoolprofile"),
        ),
        migrations.CreateModel(
            name="SubscriptionPlan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.SlugField(max_length=50, unique=True)),
                ("name", models.CharField(max_length=100)),
                ("monthly_price", models.DecimalField(decimal_places=2, default=0, max_digits=12)),
                ("student_limit", models.PositiveIntegerField(blank=True, null=True)),
                ("is_active", models.BooleanField(default=True)),
            ],
        ),
        migrations.CreateModel(
            name="SchoolSubscription",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("trial", "Trial"), ("active", "Active"),
                    ("past_due", "Past due"), ("cancelled", "Cancelled"), ("expired", "Expired")],
                    default="trial", max_length=20)),
                ("starts_on", models.DateField()),
                ("ends_on", models.DateField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("plan", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to="schools.subscriptionplan")),
                ("school", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                     related_name="subscriptions", to="schools.schoolprofile")),
            ],
        ),
    ]
