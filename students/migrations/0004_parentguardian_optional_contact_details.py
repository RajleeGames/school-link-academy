from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("students", "0003_parentguardian_school_student_school_and_more"),
    ]

    operations = [
        migrations.AddField(model_name="parentguardian", name="nida_number", field=models.CharField(blank=True, max_length=20)),
        migrations.AddField(model_name="parentguardian", name="residential_area", field=models.CharField(blank=True, max_length=180)),
        migrations.AddField(model_name="parentguardian", name="emergency_contact_name", field=models.CharField(blank=True, max_length=180)),
        migrations.AddField(model_name="parentguardian", name="emergency_contact_relationship", field=models.CharField(blank=True, max_length=80)),
        migrations.AddField(model_name="parentguardian", name="emergency_contact_phone", field=models.CharField(blank=True, max_length=30)),
    ]
