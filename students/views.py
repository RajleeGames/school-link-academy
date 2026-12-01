from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import redirect, render, get_object_or_404
from django.views.decorators.http import require_POST

from accounts.decorators import permission_required

from audit.utils import log_audit, model_to_dict_safe

from .forms import GuardianStudentLinkForm, ParentGuardianForm, StudentForm
from .models import ParentGuardian, Student


def _parent_audit_values(parent):
    """Do not duplicate sensitive identity numbers in persistent audit logs."""
    values = model_to_dict_safe(parent)
    values.pop("nida_number", None)
    return values


@permission_required("students.view")
def student_list(request):
    query = request.GET.get("q", "").strip()
    class_filter = request.GET.get("class", "").strip()
    status_filter = request.GET.get("status", "").strip()

    students = Student.objects.select_related(
        "class_level",
        "stream",
        "parent_guardian"
    ).all()

    if query:
        students = students.filter(
            Q(admission_number__icontains=query) |
            Q(first_name__icontains=query) |
            Q(middle_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(parent_guardian__full_name__icontains=query) |
            Q(parent_guardian__phone__icontains=query)
        )

    if class_filter:
        students = students.filter(class_level_id=class_filter)

    if status_filter:
        students = students.filter(status=status_filter)

    from academics.models import ClassLevel

    context = {
        "students": students,
        "classes": ClassLevel.objects.filter(is_active=True),
        "query": query,
        "class_filter": class_filter,
        "status_filter": status_filter,
    }

    return render(request, "students/student_list.html", context)


@permission_required("students.manage")
def student_create(request):
    if request.method == "POST":
        form = StudentForm(request.POST, request.FILES)

        if form.is_valid():
            student = form.save()

            log_audit(
                request,
                "create",
                obj=student,
                message=f"Admitted new student: {student}",
                old_values={},
                new_values=model_to_dict_safe(student),
            )

            messages.success(request, "Student admitted successfully.")
            return redirect("student_list")

        messages.error(request, "Please correct the student form.")

    else:
        form = StudentForm()

    return render(request, "students/student_form.html", {
        "form": form,
        "title": "Admit Student",
        "inline_parent_form": ParentGuardianForm(prefix="quick"),
    })


@permission_required("students.view")
def student_detail(request, pk):
    student = get_object_or_404(
        Student.objects.select_related(
            "class_level",
            "stream",
            "parent_guardian",
        ),
        pk=pk
    )

    return render(request, "students/student_detail.html", {
        "student": student,
    })


@permission_required("students.manage")
def student_update(request, pk):
    student = get_object_or_404(Student, pk=pk)
    old_values = model_to_dict_safe(student)

    if request.method == "POST":
        form = StudentForm(request.POST, request.FILES, instance=student)

        if form.is_valid():
            updated_student = form.save()

            log_audit(
                request,
                "update",
                obj=updated_student,
                message=f"Updated student: {updated_student}",
                old_values=old_values,
                new_values=model_to_dict_safe(updated_student),
            )

            messages.success(request, "Student updated successfully.")
            return redirect("student_detail", pk=updated_student.pk)

        messages.error(request, "Please correct the student form.")

    else:
        form = StudentForm(instance=student)

    return render(request, "students/student_form.html", {
        "form": form,
        "title": "Update Student",
        "inline_parent_form": ParentGuardianForm(prefix="quick"),
    })


@permission_required("parents.view")
def parent_list(request):
    query = request.GET.get("q", "").strip()

    parents = ParentGuardian.objects.select_related("user").all()

    if query:
        parents = parents.filter(
            Q(full_name__icontains=query) |
            Q(phone__icontains=query) |
            Q(alternative_phone__icontains=query) |
            Q(email__icontains=query)
        )

    return render(request, "students/parent_list.html", {
        "parents": Paginator(parents, 30).get_page(request.GET.get("page")),
        "query": query,
    })


@permission_required("parents.manage")
def parent_create(request):
    if request.method == "POST":
        form = ParentGuardianForm(request.POST)

        if form.is_valid():
            parent = form.save()

            log_audit(
                request,
                "create",
                obj=parent,
                message=f"Created parent / guardian: {parent}",
                old_values={},
                new_values=_parent_audit_values(parent),
            )

            messages.success(request, "Parent / guardian added successfully.")
            return redirect("parent_list")

        messages.error(request, "Please correct the parent form.")

    else:
        form = ParentGuardianForm()

    return render(request, "students/parent_form.html", {
        "form": form,
        "title": "Add Parent / Guardian",
    })


@permission_required("parents.manage")
@permission_required("students.manage")
@require_POST
def parent_create_inline(request):
    """Add a parent during admission, without persisting the unfinished student form."""
    # Reject a stale admission tab after switching schools in another tab.
    expected_school = request.POST.get("admission_school_id")
    if not getattr(request, "school", None) or (expected_school is not None and expected_school != str(request.school.pk)):
        return JsonResponse({"ok": False, "errors": {"school": [{"message": "School changed. Reopen the admission page."}]}}, status=409)
    form = ParentGuardianForm(request.POST, prefix="quick")
    if not form.is_valid():
        return JsonResponse({"ok": False, "errors": form.errors.get_json_data()}, status=400)

    with transaction.atomic():
        parent = form.save(commit=False)
        # Server-resolved school ownership; neither a school id nor portal user
        # from the browser can create a guardian login or cross school boundary.
        parent.school = request.school
        parent.user = None
        parent.save()
        log_audit(
            request, "create", obj=parent,
            message=f"Created parent / guardian during student admission: {parent}",
            old_values={}, new_values=_parent_audit_values(parent),
        )
    return JsonResponse({
        "ok": True, "id": parent.pk,
        "label": str(parent),
    }, status=201)


@permission_required("parents.manage")
def parent_update(request, pk):
    parent = get_object_or_404(ParentGuardian, pk=pk)
    old_values = _parent_audit_values(parent)

    if request.method == "POST":
        form = ParentGuardianForm(request.POST, instance=parent)

        if form.is_valid():
            updated_parent = form.save()

            log_audit(
                request,
                "update",
                obj=updated_parent,
                message=f"Updated parent / guardian: {updated_parent}",
                old_values=old_values,
                new_values=_parent_audit_values(updated_parent),
            )

            messages.success(request, "Parent / guardian updated successfully.")
            return redirect("parent_list")

        messages.error(request, "Please correct the parent form.")

    else:
        form = ParentGuardianForm(instance=parent)

    return render(request, "students/parent_form.html", {
        "form": form,
        "title": "Update Parent / Guardian",
        "parent": parent,
    })


@permission_required("parents.manage")
@permission_required("students.manage")
def parent_students_manage(request, pk):
    """Explicitly link an existing student to this school's primary guardian."""
    parent = get_object_or_404(ParentGuardian, pk=pk, school=request.school)
    form = GuardianStudentLinkForm(
        request.POST or None, school=request.school, guardian=parent,
    )
    if request.method == "POST" and form.is_valid():
        selected = form.cleaned_data["student"]
        with transaction.atomic():
            student = get_object_or_404(
                Student.objects.select_for_update(), pk=selected.pk, school=request.school,
            )
            previous = student.parent_guardian_id
            if previous != parent.pk:
                if not form.cleaned_data["confirm_reassignment"]:
                    form.add_error("confirm_reassignment", "Confirm the guardian change before saving.")
                else:
                    old_values = model_to_dict_safe(student)
                    student.parent_guardian = parent
                    student.save(update_fields=["parent_guardian", "updated_at"])
                    log_audit(request, "update", obj=student,
                              message=f"Changed primary guardian for student {student.admission_number}",
                              old_values=old_values, new_values=model_to_dict_safe(student))
                    messages.success(request, "Student linked. The former guardian no longer sees this student in their portal.")
                    return redirect("parent_students_manage", pk=parent.pk)
            else:
                messages.info(request, "This student is already linked to the selected guardian.")
                return redirect("parent_students_manage", pk=parent.pk)

    students = Student.objects.filter(school=request.school, parent_guardian=parent).select_related(
        "class_level", "stream",
    ).order_by("class_level__order", "first_name", "last_name")
    return render(request, "students/parent_students_manage.html", {
        "parent": parent, "students": students, "form": form,
    })


@permission_required("admissions.view")
def admission_list(request):
    query = request.GET.get("q", "").strip()
    class_filter = request.GET.get("class", "").strip()
    boarding_filter = request.GET.get("boarding", "").strip()
    status_filter = request.GET.get("status", "").strip()

    admissions = Student.objects.select_related(
        "class_level",
        "stream",
        "parent_guardian"
    ).all()

    if query:
        admissions = admissions.filter(
            Q(admission_number__icontains=query) |
            Q(first_name__icontains=query) |
            Q(middle_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(parent_guardian__full_name__icontains=query) |
            Q(parent_guardian__phone__icontains=query)
        )

    if class_filter:
        admissions = admissions.filter(class_level_id=class_filter)

    if boarding_filter:
        admissions = admissions.filter(boarding_status=boarding_filter)

    if status_filter:
        admissions = admissions.filter(status=status_filter)

    from academics.models import ClassLevel

    context = {
        "admissions": admissions,
        "classes": ClassLevel.objects.filter(is_active=True),
        "query": query,
        "class_filter": class_filter,
        "boarding_filter": boarding_filter,
        "status_filter": status_filter,
        "boarding_choices": Student.BOARDING_CHOICES,
        "status_choices": Student.STATUS_CHOICES,
    }

    return render(request, "students/admission_list.html", context)
