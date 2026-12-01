"""Deliver uploaded school files only after checking the current tenant.

IMPORTANT: Production Nginx must proxy /media/ to Django, not serve MEDIA_ROOT
directly with an alias. Application authorization cannot protect a direct alias.
"""

import mimetypes

from django.core.files.storage import default_storage
from django.http import FileResponse, Http404
from django.views.decorators.http import require_GET

from accounts.permissions import get_user_role, user_has_permission

from .models import SchoolProfile


@require_GET
def serve_school_media(request, asset_path):
    school = getattr(request, "school", None)
    if not request.user.is_authenticated:
        raise Http404("File not found")
    if (
        not asset_path or asset_path.startswith("/")
        or "\\" in asset_path
        or any(part in ("", ".", "..") for part in asset_path.split("/"))
    ):
        raise Http404("File not found")

    from discipline.models import DisciplineRecord
    from expenses.models import Expense
    from homework.models import Homework, HomeworkSubmission
    from library.models import Book
    from staff.models import StaffProfile
    from students.models import Student

    # Parent accounts can access only their own children's student photos.
    # Other operational files require the same module permissions as the pages.
    fields = (
        (Student, "photo", "students.view"),
        (StaffProfile, "photo", "staff.view"),
        (Expense, "receipt_file", "expenses.view"),
        (Homework, "attachment", "homework.view"),
        (HomeworkSubmission, "submitted_file", "homework.view"),
        (DisciplineRecord, "attachment", "discipline.view"),
        (Book, "cover_image", "library.view"),
    )
    if school is None:
        # On /platform/ no school tenant is selected. A platform superuser may
        # view registered SCHOOL LOGOS only, never a tenant's private files.
        permitted = bool(
            request.user.is_superuser and asset_path.startswith("schools/logos/")
            and SchoolProfile.objects.filter(logo=asset_path).exists()
        )
        if not permitted:
            raise Http404("File not found")
    else:
        permitted = SchoolProfile.objects.filter(pk=school.pk, logo=asset_path).exists()
    if not permitted and school is not None:
        role = get_user_role(request.user)
        if role == "parent":
            permitted = Student.objects.filter(
                photo=asset_path, parent_guardian__user=request.user,
            ).exists()
        else:
            permitted = any(
                user_has_permission(request.user, permission)
                and model.objects.filter(**{field: asset_path}).exists()
                for model, field, permission in fields
            )
    if not permitted or not default_storage.exists(asset_path):
        raise Http404("File not found")

    content_type = mimetypes.guess_type(asset_path)[0] or "application/octet-stream"
    # FileField uploads (homework, expense receipts, submissions, etc.) may
    # contain HTML or other active content. Never let a user-uploaded document
    # execute as same-origin HTML in the school's authenticated application.
    safe_inline_images = {"image/png", "image/jpeg", "image/gif", "image/webp"}
    as_attachment = content_type not in safe_inline_images
    response = FileResponse(
        default_storage.open(asset_path, "rb"),
        as_attachment=as_attachment,
        content_type=content_type if not as_attachment else "application/octet-stream",
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "sandbox"
    response["Cross-Origin-Resource-Policy"] = "same-origin"
    response["Referrer-Policy"] = "no-referrer"
    return response
