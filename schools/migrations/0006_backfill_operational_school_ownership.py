"""Attach all existing operational rows to the sole legacy school.

This migration is additive and never deletes, renumbers, or replaces records.
It refuses to guess ownership if multiple schools already exist.
"""

from django.db import migrations


APP_LABELS = (
    "academics", "students", "staff", "fees", "attendance", "exams",
    "expenses", "discipline", "homework", "hostel", "inventory", "library",
    "payroll", "timetable", "transport", "audit",
)


def attach_existing_rows(apps, schema_editor):
    db = schema_editor.connection.alias
    School = apps.get_model("schools", "SchoolProfile")
    schools = list(School.objects.using(db).values_list("pk", flat=True)[:2])
    operational_models = [
        model for app in APP_LABELS
        for model in apps.get_app_config(app).get_models()
        if any(f.name == "school" for f in model._meta.fields)
    ]
    if len(schools) > 1:
        if any(model.objects.using(db).filter(school_id__isnull=True).exists() for model in operational_models):
            raise RuntimeError(
                "Multiple schools exist with unassigned legacy records. "
                "Resolve ownership in a backup before continuing; migration will not guess."
            )
        return
    if len(schools) == 0:
        if any(model.objects.using(db).exists() for model in operational_models):
            raise RuntimeError("Legacy records exist without a School Profile. Create the original school before migrating.")
        return
    school_id = schools[0]
    for model in operational_models:
        model.objects.using(db).filter(school_id__isnull=True).update(school_id=school_id)


class Migration(migrations.Migration):
    dependencies = [
        ("schools", "0005_alter_schoolbranch_code_and_more"),
        ("accounts", "0003_backfill_memberships"),
        ("academics", "0002_academicyear_school_classlevel_school_stream_school_and_more"),
        ("students", "0003_parentguardian_school_student_school_and_more"),
        ("staff", "0003_staffprofile_school_alter_staffprofile_staff_id_and_more"),
        ("fees", "0003_feecategory_school_feepayment_school_and_more"),
        ("attendance", "0002_staffattendance_school_studentattendance_school"),
        ("exams", "0002_exam_school_examresult_school_examtype_school_and_more"),
        ("expenses", "0002_expense_school_expensecategory_school_and_more"),
        ("discipline", "0002_disciplinecategory_school_disciplinefollowup_school_and_more"),
        ("homework", "0002_homework_school_homeworksubmission_school"),
        ("hostel", "0002_boardingallocation_school_hostel_school_and_more"),
        ("inventory", "0002_inventorycategory_school_inventoryitem_school_and_more"),
        ("library", "0002_book_school_bookcategory_school_borrowrecord_school_and_more"),
        ("payroll", "0004_payrollrecord_school_salarystructure_school"),
        ("timetable", "0002_room_school_timeslot_school_timetableentry_school_and_more"),
        ("transport", "0002_driver_school_studenttransportassignment_school_and_more"),
        ("audit", "0002_auditlog_school"),
    ]

    operations = [migrations.RunPython(attach_existing_rows, migrations.RunPython.noop)]
