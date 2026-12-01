from django.contrib import messages
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView, LogoutView
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import update_session_auth_hash
from django.db.models import Q
from django.db import transaction
from django.core.exceptions import ValidationError, PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from django.utils import timezone
from django.utils.translation import gettext as _
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from pathlib import Path
import uuid
from attendance.models import StudentAttendance
from exams.models import ExamResult
from fees.models import FeePayment, StudentInvoice
from students.models import ParentGuardian
from django.db.models import Count, Q, Sum
from accounts.decorators import permission_required
from accounts.permissions import get_user_role, user_has_permission, get_role_permissions
from decimal import Decimal
from audit.utils import log_audit, model_to_dict_safe
from fees.utils import build_invoice_fee_breakdown
from .forms import (
    AdminUserPasswordResetForm,
    CreateParentLoginForm,
    SchoolLoginForm,
    UserProfileRoleForm,
    ParentPortalDocumentForm,
    ParentPortalNoticeForm,
)
from .models import (ParentPortalDocument, ParentPortalNotice, SchoolMembership,
                     UserProfile, VerifiedLoginContact)
from .parent_services import (
    parent_audience, parent_for_request, parent_summary,
    visible_parent_documents, visible_parent_notices,
)


@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("code", "new_password", "confirm_password")
def parent_phone_activation(request):
    """Public activation for new parent accounts with unusable passwords."""
    from django.contrib.auth.password_validation import validate_password
    from django.db import IntegrityError
    from .parent_activation import (activation_available, activate_parent_phone,
                                    send_parent_activation_code)

    # The underlying password/code are never logged or interpolated into a URL.
    # Django middleware still supplies CSRF protection to this public POST.
    enabled = activation_available()
    action = request.POST.get("action", "") if request.method == "POST" else ""
    if request.method == "POST":
        if not enabled:
            messages.error(request, _("Parent phone activation is not available yet. Contact your school."))
        elif action == "request":
            send_parent_activation_code(
                phone=request.POST.get("phone", "")[:60],
                remote_address=request.META.get("REMOTE_ADDR", "")[:64],
            )
            messages.info(request, _("If your school prepared this number, an activation code will arrive shortly. Check your SMS."))
        elif action == "verify":
            phone = request.POST.get("phone", "")[:60]
            code = request.POST.get("code", "")[:20]
            password = request.POST.get("new_password", "")
            confirmation = request.POST.get("confirm_password", "")
            if not password or password != confirmation:
                messages.error(request, _("Your passwords do not match."))
            else:
                try:
                    validate_password(password)
                except ValidationError as exc:
                    for error in exc.messages:
                        messages.error(request, error)
                else:
                    try:
                        status = activate_parent_phone(
                            phone=phone, code=code, password=password,
                            remote_address=request.META.get("REMOTE_ADDR", "")[:64],
                        )
                    except IntegrityError:
                        status = "invalid"
                    if status == "activated":
                        messages.success(request, _("Your phone is verified. Sign in using your phone number and new password."))
                        return redirect("login")
                    messages.error(request, _("That code is invalid or expired. Request another code if needed."))
        else:
            messages.error(request, _("Choose an activation action."))
        return redirect("parent_phone_activation")

    return render(request, "accounts/parent_phone_activation.html", {
        "activation_enabled": enabled,
    })


def user_safe_values(user_obj):
    if not user_obj:
        return {}

    profile = getattr(user_obj, "account_profile", None)

    data = {
        "id": str(user_obj.pk),
        "username": user_obj.username,
        "email": user_obj.email,
        "first_name": user_obj.first_name,
        "last_name": user_obj.last_name,
        "is_active": str(user_obj.is_active),
        "is_staff": str(user_obj.is_staff),
        "is_superuser": str(user_obj.is_superuser),
        "last_login": str(user_obj.last_login) if user_obj.last_login else "",
        "date_joined": str(user_obj.date_joined) if user_obj.date_joined else "",
    }

    if profile:
        data.update({
            "profile_id": str(profile.pk),
            "role": profile.role,
            "phone": profile.phone,
            "is_active_profile": str(profile.is_active_profile),
        })

    return data


def get_role_redirect(user):
    if user.is_superuser:
        return "dashboard"

    profile = getattr(user, "account_profile", None)

    if not profile:
        return "dashboard"

    if not profile.is_active_profile:
        return "login"

    if get_user_role(user) == "parent":
        return "parent_portal_home"

    return "dashboard"


@login_required
def account_security(request):
    """Self-service verified contact enrollment and protected replacements."""
    from .identity import request_contact_code, verify_contact_code

    if request.method == "POST":
        kind = (request.POST.get("kind") or "")[:8]
        action = request.POST.get("action")
        try:
            if action == "request":
                request_contact_code(
                    user=request.user, kind=kind,
                    value=request.POST.get("destination", ""),
                    password=request.POST.get("password", ""),
                    school_id=request.session.get("schoollink_school_id"),
                )
                messages.success(request, _("A verification code has been sent. It expires in five minutes."))
            elif action == "verify":
                verified = verify_contact_code(user=request.user, kind=kind,
                                               code=request.POST.get("code", ""))
                if verified is None:
                    raise ValidationError(_("Invalid verification code."))
                log_audit(request, "update", app_label="accounts",
                          model_name="verifiedlogincontact", object_id=str(request.user.pk),
                          object_repr=request.user.username,
                          message=f"Verified {kind} login identity / contact change.",
                          old_values={}, new_values={"kind": kind})
                messages.success(request, _("Your verified login contact is ready."))
            else:
                messages.error(request, _("Unsupported security action."))
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        return redirect("account_security")

    contacts = {contact.kind: contact for contact in VerifiedLoginContact.objects.filter(user=request.user)}
    return render(request, "accounts/account_security.html", {
        "phone_identity": contacts.get("phone"),
        "email_identity": contacts.get("email"),
    })


class SchoolLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = SchoolLoginForm

    def form_valid(self, form):
        user = form.get_user()
        profile = getattr(user, "account_profile", None)

        if profile and not profile.is_active_profile:
            log_audit(
                self.request,
                "login",
                app_label="auth",
                model_name="user",
                object_id=str(user.pk),
                object_repr=user.username,
                message=f"Blocked login attempt for inactive account: {user.username}",
                old_values={},
                new_values=user_safe_values(user),
            )

            messages.error(
                self.request,
                "Your account is inactive. Contact administrator."
            )
            return redirect("login")

        response = super().form_valid(form)

        log_audit(
            self.request,
            "login",
            app_label="auth",
            model_name="user",
            object_id=str(user.pk),
            object_repr=user.username,
            message=f"User logged in: {user.username}",
            old_values={},
            new_values=user_safe_values(user),
        )

        return response

    def get_success_url(self):
        return_url = get_role_redirect(self.request.user)
        return redirect(return_url).url


class SchoolLogoutView(LogoutView):
    next_page = "login"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            user = request.user

            log_audit(
                request,
                "logout",
                app_label="auth",
                model_name="user",
                object_id=str(user.pk),
                object_repr=user.username,
                message=f"User logged out: {user.username}",
                old_values=user_safe_values(user),
                new_values={},
            )

        return super().dispatch(request, *args, **kwargs)


@login_required
def password_change(request):
    """Enforce a real first-sign-in password change for invited school users."""
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        updated_user = form.save()
        update_session_auth_hash(request, updated_user)
        profile = getattr(updated_user, "account_profile", None)
        if profile is not None:
            profile.must_change_password = False
            profile.save(update_fields=["must_change_password"])
        messages.success(request, "Password changed successfully.")
        return redirect("account_redirect")
    return render(request, "accounts/password_change.html", {"form": form})


@login_required
def account_redirect(request):
    return redirect(get_role_redirect(request.user))


@permission_required("users.roles.view")
def user_role_list(request):
    users = User.objects.filter(
        school_memberships__school=request.school, school_memberships__is_active=True,
        is_superuser=False,
    ).select_related("account_profile").distinct().order_by("username")

    query = request.GET.get("q", "").strip()
    role = request.GET.get("role", "").strip()

    if query:
        users = users.filter(
            Q(username__icontains=query)
            | Q(email__icontains=query)
            | Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
        )

    if role:
        users = users.filter(school_memberships__school=request.school, school_memberships__role=role)

    context = {
        "users": users,
        "query": query,
        "selected_role": role,
        "role_choices": UserProfile.ROLE_CHOICES,
    }

    return render(request, "accounts/user_role_list.html", context)


@permission_required("users.roles.manage")
def user_role_update(request, pk):
    user_obj = get_object_or_404(
        User.objects.filter(school_memberships__school=request.school, is_superuser=False).select_related("account_profile"),
        pk=pk
    )

    # A global profile must not be edited by one school for a shared identity.
    if user_obj.school_memberships.exclude(school=request.school).exists():
        if request.method != "GET":
            raise PermissionDenied("Use school-specific permissions for shared accounts.")
        return redirect("user_permission_update", pk=user_obj.pk)

    if not hasattr(user_obj, "account_profile"):
        UserProfile.objects.create(user=user_obj)

    profile = user_obj.account_profile
    old_values = model_to_dict_safe(profile)

    if request.method == "POST":
        form = UserProfileRoleForm(request.POST, instance=profile)

        if form.is_valid():
            updated_profile = form.save()

            log_audit(
                request,
                "update",
                obj=updated_profile,
                message=f"Updated user role/profile for: {user_obj.username}",
                old_values=old_values,
                new_values=model_to_dict_safe(updated_profile),
            )

            messages.success(request, "User role updated successfully.")
            return redirect("user_role_list")

        messages.error(request, "Please correct the role form.")
    else:
        form = UserProfileRoleForm(instance=profile)

    return render(request, "accounts/user_role_form.html", {
        "form": form,
        "user_obj": user_obj,
    })



@permission_required("users.password.reset")
@sensitive_post_parameters("new_password", "confirm_password")
def user_reset_password(request, pk):
    user_obj = get_object_or_404(
        User.objects.filter(school_memberships__school=request.school, is_superuser=False).select_related("account_profile"),
        pk=pk
    )

    # Passwords are global identities, not school-local credentials.
    # Never let one tenant take over an account with another membership.
    target = get_object_or_404(SchoolMembership, school=request.school,
                               user=user_obj, is_active=True)
    if user_obj.school_memberships.exclude(school=request.school).exists():
        raise PermissionDenied("Shared account password recovery must be handled by the account owner or platform support.")
    actor_role = get_user_role(request.user)
    if actor_role != "admin" and not set(get_role_permissions(target.role)).issubset(get_role_permissions(actor_role)):
        raise PermissionDenied("You cannot reset the password of a more privileged account.")

    if request.method == "POST":
        form = AdminUserPasswordResetForm(request.POST)

        if form.is_valid():
            old_values = user_safe_values(user_obj)

            new_password = form.cleaned_data["new_password"]
            must_change_password = form.cleaned_data.get("must_change_password", True)

            user_obj.set_password(new_password)
            user_obj.save(update_fields=["password"])

            profile = getattr(user_obj, "account_profile", None)

            if profile:
                profile.must_change_password = must_change_password
                profile.save(update_fields=["must_change_password"])

            new_values = user_safe_values(user_obj)
            new_values["password"] = "Password was reset by admin"
            new_values["must_change_password"] = str(must_change_password)

            log_audit(
                request,
                "update",
                app_label="auth",
                model_name="user",
                object_id=str(user_obj.pk),
                object_repr=user_obj.username,
                message=f"Admin reset password for user: {user_obj.username}",
                old_values=old_values,
                new_values=new_values,
            )

            messages.success(
                request,
                f"Password for {user_obj.username} was reset successfully."
            )
            return redirect("user_role_list")

        messages.error(request, "Please correct the password form.")
    else:
        form = AdminUserPasswordResetForm()

    return render(request, "accounts/user_reset_password.html", {
        "form": form,
        "user_obj": user_obj,
    })

@permission_required("parent.portal.view")
def parent_portal_home(request):
    parent = parent_for_request(request)
    if not parent:
        if user_has_permission(request.user, "parents.manage"):
            # Staff should use the school inbox, not a family dashboard with
            # links that require a ParentGuardian record and lead to 404s.
            return redirect("staff_parent_inbox")
        raise Http404("No parent profile is linked to this account and school.")
    summary = parent_summary(parent)
    return render(request, "accounts/parent_portal_home.html", {
        "parent": parent,
        **summary,
    })


def get_parent_student_or_404(request, student_id):
    parent = parent_for_request(request)

    if not parent:
        messages.error(request, "Parent profile not found.")
        return None, None

    student = get_object_or_404(
        parent.students.filter(school_id=request.school.pk).select_related(
            "class_level",
            "stream",
            "parent_guardian",
        ),
        pk=student_id
    )

    return parent, student

@permission_required("parent.invoices.view")
def parent_student_invoices(request, student_id):
    parent, student = get_parent_student_or_404(request, student_id)

    if not student:
        return redirect("parent_portal_home")

    invoices = StudentInvoice.objects.filter(
        student=student,
        school_id=request.school.pk,
    ).select_related(
        "academic_year",
        "term",
    ).prefetch_related(
        "items",
        "items__category",
        "payments",
        "payments__fee_item",
    ).order_by("-invoice_date", "-id")

    for invoice in invoices:
        # Parent GET requests must be read-only; the school finance workflow
        # creates invoice items, not someone simply opening a parent page.
        invoice.parent_total = invoice.total_amount
        invoice.parent_discount = invoice.discount_amount
        invoice.parent_paid_total = invoice.paid_amount
        invoice.parent_balance = invoice.balance
        invoice.parent_status = invoice.status
        invoice.parent_fee_breakdown = build_invoice_fee_breakdown(invoice)

    return render(request, "accounts/parent_student_invoices.html", {
        "parent": parent,
        "student": student,
        "invoices": invoices,
    })


@permission_required("parent.payments.view")
def parent_student_payments(request, student_id):
    parent, student = get_parent_student_or_404(request, student_id)

    if not student:
        return redirect("parent_portal_home")

    payments = FeePayment.objects.filter(
        invoice__student=student,
        school_id=request.school.pk,
        invoice__school_id=request.school.pk,
    ).select_related(
        "invoice",
        "invoice__academic_year",
        "invoice__term",
    ).order_by("-payment_date", "-id")

    return render(request, "accounts/parent_student_payments.html", {
        "parent": parent,
        "student": student,
        "payments": payments,
    })


@permission_required("parent.results.view")
def parent_student_results(request, student_id):
    parent, student = get_parent_student_or_404(request, student_id)

    if not student:
        return redirect("parent_portal_home")

    student_exam_results = ExamResult.objects.filter(
        student=student,
        school_id=request.school.pk,
        exam__school_id=request.school.pk,
        exam__status="published",
        exam__is_active=True,
    ).select_related(
        "exam",
        "exam__exam_type",
        "exam__academic_year",
        "exam__term",
    ).order_by(
        "-exam__start_date",
        "-exam_id",
    )

    exam_options = []
    used_exam_ids = set()

    for result in student_exam_results:
        if result.exam_id and result.exam_id not in used_exam_ids:
            used_exam_ids.add(result.exam_id)
            exam_options.append(result.exam)

    selected_exam_id = request.GET.get("exam", "").strip()

    if not selected_exam_id and exam_options:
        selected_exam_id = str(exam_options[0].id)
    # Never pass an arbitrary query parameter to the results lookup. Parents
    # may select only exams already proven to have published results for this
    # child in the current school.
    if selected_exam_id not in {str(exam.pk) for exam in exam_options}:
        selected_exam_id = ""

    selected_exam = None
    results = ExamResult.objects.none()

    total_marks = 0
    subject_count = 0
    average_marks = 0
    class_position = None
    total_students = 0
    highest_total = 0

    if selected_exam_id:
        results = ExamResult.objects.filter(
            student=student,
            school_id=request.school.pk,
            exam_id=selected_exam_id,
            exam__school_id=request.school.pk,
            exam__status="published",
            exam__is_active=True,
        ).select_related(
            "exam",
            "exam__exam_type",
            "exam__academic_year",
            "exam__term",
            "subject",
            "teacher",
        ).order_by(
            "subject__name",
        )

        selected_exam = results.first().exam if results.exists() else None

        summary = results.aggregate(
            total=Sum("marks"),
            subjects=Count("id"),
        )

        total_marks = summary["total"] or 0
        subject_count = summary["subjects"] or 0

        if subject_count:
            average_marks = total_marks / subject_count

        class_results = ExamResult.objects.filter(
            exam_id=selected_exam_id,
            school_id=request.school.pk,
            student__school_id=request.school.pk,
            student__class_level=student.class_level,
            exam__status="published",
            exam__school_id=request.school.pk,
            exam__is_active=True,
        )

        if student.stream:
            class_results = class_results.filter(student__stream=student.stream)

        rankings = list(
            class_results.values(
                "student_id"
            ).annotate(
                total=Sum("marks"),
                subjects=Count("id"),
            ).order_by(
                "-total",
                "student_id",
            )
        )

        total_students = len(rankings)

        if rankings:
            highest_total = rankings[0]["total"] or 0

        for index, item in enumerate(rankings, start=1):
            if item["student_id"] == student.id:
                class_position = index
                break

    return render(request, "accounts/parent_student_results.html", {
        "parent": parent,
        "student": student,
        "results": results,
        "exam_options": exam_options,
        "selected_exam_id": selected_exam_id,
        "selected_exam": selected_exam,
        "total_marks": total_marks,
        "subject_count": subject_count,
        "average_marks": average_marks,
        "class_position": class_position,
        "total_students": total_students,
        "highest_total": highest_total,
    })


@permission_required("parent.attendance.view")
def parent_student_attendance(request, student_id):
    parent, student = get_parent_student_or_404(request, student_id)

    if not student:
        return redirect("parent_portal_home")

    today = timezone.localdate()

    attendance_records = StudentAttendance.objects.filter(
        student=student,
        school_id=request.school.pk,
    ).order_by("-date")

    return render(request, "accounts/parent_student_attendance.html", {
        "parent": parent,
        "student": student,
        "attendance_records": attendance_records,
        "today": today,
    })


@permission_required("parent.portal.view")
def parent_notifications(request):
    parent = parent_for_request(request)
    summary = parent_summary(parent) if parent else {"notifications": [], "unread_count": 0}
    return render(request, "accounts/parent_notifications.html", {
        "parent": parent, "notifications": summary["notifications"], "unread_count": summary["unread_count"],
    })


@permission_required("parent.portal.view")
def parent_documents(request):
    parent = parent_for_request(request)
    return render(request, "accounts/parent_documents.html", {
        "parent": parent,
        "documents": visible_parent_documents(parent) if parent else [],
    })


@login_required
def parent_document_download(request, pk):
    # A parent can access only a published school/class/own-child document.
    # Authorized staff may inspect drafts belonging to their own school.
    school = getattr(request, "school", None)
    if school is None:
        raise Http404("Document not found")
    document = get_object_or_404(
        ParentPortalDocument.objects.filter(school_id=school.pk), pk=pk,
    )
    if not user_has_permission(request.user, "parents.manage"):
        if not user_has_permission(request.user, "parent.portal.view"):
            raise Http404("Document not found")
        parent = parent_for_request(request)
        if not parent:
            raise Http404("Document not found")
        _, audience = parent_audience(parent)
        if not ParentPortalDocument.objects.filter(
            school_id=parent.school_id, pk=pk, is_published=True,
        ).filter(audience).exists():
            raise Http404("Document not found")
    if not document.document:
        raise Http404("Document not found")
    try:
        response = FileResponse(
            document.document.open("rb"), as_attachment=True,
            filename=Path(document.document.name).name,
        )
    except (OSError, ValueError):
        raise Http404("Document unavailable")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@permission_required("parents.manage")
def parent_materials_manage(request):
    return render(request, "accounts/parent_materials_manage.html", {
        "notices": ParentPortalNotice.objects.filter(school_id=request.school.pk)[:50],
        "documents": ParentPortalDocument.objects.filter(school_id=request.school.pk)[:50],
    })


@permission_required("parents.manage")
def parent_notice_create(request):
    form = ParentPortalNoticeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        notice = form.save(commit=False)
        notice.created_by = request.user
        notice.save()
        messages.success(request, "Parent notice saved. Only published notices are visible to parents.")
        return redirect("parent_materials_manage")
    return render(request, "accounts/parent_material_form.html", {
        "form": form, "heading": "Create parent notice", "is_document": False,
    })


@permission_required("parents.manage")
def parent_notice_edit(request, pk):
    notice = get_object_or_404(ParentPortalNotice.objects.filter(school_id=request.school.pk), pk=pk)
    form = ParentPortalNoticeForm(request.POST or None, instance=notice)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Parent notice updated. Unpublished notices are hidden immediately.")
        return redirect("parent_materials_manage")
    return render(request, "accounts/parent_material_form.html", {
        "form": form, "heading": "Edit parent notice", "is_document": False,
    })


@permission_required("parents.manage")
def parent_document_create(request):
    form = ParentPortalDocumentForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        document = form.save(commit=False)
        document.uploaded_by = request.user
        document.save()
        messages.success(request, "Parent document saved. Only published documents are visible to parents.")
        return redirect("parent_materials_manage")
    return render(request, "accounts/parent_material_form.html", {
        "form": form, "heading": "Upload parent document", "is_document": True,
    })


@permission_required("parents.manage")
def parent_document_edit(request, pk):
    document = get_object_or_404(ParentPortalDocument.objects.filter(school_id=request.school.pk), pk=pk)
    form = ParentPortalDocumentForm(request.POST or None, request.FILES or None, instance=document)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Parent document updated. Unpublished documents are hidden immediately.")
        return redirect("parent_materials_manage")
    return render(request, "accounts/parent_material_form.html", {
        "form": form, "heading": "Edit parent document", "is_document": True,
    })


@permission_required("parents.login.manage")
@transaction.atomic
def create_parent_login(request, pk):
    parent = get_object_or_404(ParentGuardian, pk=pk)

    if parent.user:
        messages.warning(request, "This parent already has a login account.")
        return redirect("parent_list")

    old_parent_values = model_to_dict_safe(parent)

    if request.method == "POST":
        form = CreateParentLoginForm(request.POST, parent=parent)

        if form.is_valid():
            user = User.objects.create_user(
                # An opaque internal identifier; never displayed as a parent
                # credential or used in a parent-facing message.
                username=f"parent_{uuid.uuid4().hex}",
                password=None,
                email=parent.email or "",
                first_name=parent.full_name,
            )

            profile = user.account_profile
            old_profile_values = model_to_dict_safe(profile)

            profile.role = "parent"
            profile.phone = "+" + form.cleaned_data["normalized_phone"]
            profile.must_change_password = False
            profile.save(update_fields=["role", "phone", "must_change_password"])

            SchoolMembership.objects.update_or_create(
                school=request.school, user=user,
                defaults={"role": "parent", "is_active": True},
            )

            parent.user = user
            parent.save()

            log_audit(
                request,
                "create",
                app_label="auth",
                model_name="user",
                object_id=str(user.pk),
                object_repr=user.username,
                message=f"Created parent login user account for: {parent.full_name}",
                old_values={},
                new_values=user_safe_values(user),
            )

            log_audit(
                request,
                "update",
                obj=profile,
                message=f"Updated new parent user profile for: {user.username}",
                old_values=old_profile_values,
                new_values=model_to_dict_safe(profile),
            )

            log_audit(
                request,
                "update",
                obj=parent,
                message=f"Linked parent / guardian to login user: {user.username}",
                old_values=old_parent_values,
                new_values=model_to_dict_safe(parent),
            )

            messages.success(request, _("Parent account prepared. Ask the guardian to activate it with their own phone and SMS code."))
            return redirect("parent_list")

        messages.error(request, _("Please review the parent phone confirmation."))
    else:
        form = CreateParentLoginForm(parent=parent)

    return render(request, "accounts/create_parent_login.html", {
        "form": form,
        "parent": parent,
    })
