from django.contrib import messages
from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.db.models import Case, IntegerField, Q, Sum, Value, When
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.core.paginator import Paginator
from django.views.decorators.http import require_POST
from django.utils.http import url_has_allowed_host_and_scheme
import secrets

from accounts.decorators import permission_required
from accounts.permissions import user_has_permission

from audit.utils import log_audit, model_to_dict_safe

from .forms import (
    SchoolBranchForm,
    SchoolProfileForm,
    SystemSettingForm,
    UserPermissionForm,
    PlatformSchoolCreateForm,
    PlatformPlanForm, PlatformSubscriptionForm, PlatformSubscriptionPaymentForm,
    PublicSchoolApplicationForm, PlatformApplicationDecisionForm,
)
from .models import (
    SchoolApplication, SchoolBranch, SchoolProfile, SchoolSubscription,
    SchoolSubscriptionPayment, SubscriptionPlan, SystemSetting,
)
from accounts.models import SchoolMembership, UserProfile
from .platform_services import (
    create_school_and_administrator, assign_initial_trial,
    subscription_access, enforced_school_plan,
)
from .invitations import school_admin_invitation_url


platform_only = user_passes_test(
    lambda user: user.is_authenticated and user.is_active and user.is_superuser,
    login_url="login",
)


def plan_catalog():
    """Keep the familiar Starter → Professional → Enterprise order."""
    rank = Case(
        When(code="starter", then=Value(0)),
        When(code="professional", then=Value(1)),
        When(code="enterprise", then=Value(2)),
        default=Value(3), output_field=IntegerField(),
    )
    return SubscriptionPlan.objects.alias(_display_order=rank).order_by("_display_order", "monthly_price", "name")


@login_required
def select_school(request):
    allowed = SchoolProfile.objects.filter(is_active=True).order_by("name")
    if not request.user.is_superuser:
        allowed = allowed.filter(memberships__user=request.user, memberships__is_active=True)
    if request.method == "POST":
        school = get_object_or_404(allowed, pk=request.POST.get("school_id"))
        request.session["schoollink_school_id"] = school.pk
        next_url = request.POST.get("next", "")
        # The main dashboard requires dashboard.view. A parent selecting their
        # school (including on return from Account Security) must instead land
        # in their own portal, not on the staff dashboard's 403 page.
        if not next_url or next_url == "/" or not url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            selected_role = None
            if not request.user.is_superuser:
                selected_role = SchoolMembership.objects.filter(
                    school_id=school.pk, user_id=request.user.pk, is_active=True,
                ).values_list("role", flat=True).first()
            next_url = reverse("parent_portal_home" if selected_role == "parent" else "dashboard")
        return redirect(next_url)
    return render(request, "schools/select_school.html", {"schools": allowed, "next": request.GET.get("next", "/")})


@platform_only
def platform_dashboard(request):
    from communications.models import SchoolSMSConfiguration, SchoolSMSDispatchLog, SMSRecipient

    query = request.GET.get("q", "").strip()[:120]
    status = request.GET.get("status", "").strip()
    schools = SchoolProfile.objects.order_by("name")
    if query:
        schools = schools.filter(Q(name__icontains=query) | Q(short_name__icontains=query) |
                                 Q(email__icontains=query) | Q(registration_number__icontains=query))
    if status == "active":
        schools = schools.filter(is_active=True)
    elif status == "inactive":
        schools = schools.filter(is_active=False)
    paginated = Paginator(schools, 30).get_page(request.GET.get("page"))
    for school in paginated:
        school.subscription_display = subscription_access(school)
    return render(request, "schools/platform_dashboard.html", {
        "schools": paginated, "query": query, "status": status,
        "schools_total": SchoolProfile.objects.count(),
        "schools_active": SchoolProfile.objects.filter(is_active=True).count(),
        "applications_pending": SchoolApplication.objects.filter(status="pending").count(),
        "subscriptions_active": SchoolSubscription.objects.filter(status__in=["trial", "active"]).values("school_id").distinct().count(),
        "recorded_receipts": SchoolSubscriptionPayment.objects.aggregate(total=Sum("amount"))["total"] or 0,
        "school_sms_credits": SchoolSMSConfiguration.objects.aggregate(
            total=Sum("available_credits"),
        )["total"] or 0,
        "school_sms_submitted": (
            SMSRecipient.all_objects.filter(status=SMSRecipient.SUBMITTED).count()
            + SchoolSMSDispatchLog.objects.filter(status=SchoolSMSDispatchLog.STATUS_SUBMITTED).count()
        ),
        "school_sms_issues": (
            SMSRecipient.all_objects.filter(status__in=[
                SMSRecipient.UNKNOWN, SMSRecipient.FAILED, SMSRecipient.SKIPPED,
            ]).count()
            + SchoolSMSDispatchLog.objects.filter(status__in=[
                SchoolSMSDispatchLog.STATUS_UNKNOWN, SchoolSMSDispatchLog.STATUS_REJECTED,
                SchoolSMSDispatchLog.STATUS_BLOCKED,
            ]).count()
        ),
    })


@platform_only
def platform_create_school(request):
    if not getattr(settings, "SCHOOLLINK_MULTI_SCHOOL_ENABLED", False) and SchoolProfile.objects.exists():
        messages.warning(
            request,
            "School onboarding is paused in safe mode. Complete the private-media and "
            "integration checks before enabling additional schools.",
        )
        return redirect("platform_dashboard")
    form = PlatformSchoolCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        values = form.cleaned_data
        try:
            with transaction.atomic():
                school, _ = create_school_and_administrator(
                    name=values["school_name"], short_name=values["school_short_name"],
                    school_type=values["school_type"], school_mode=values["school_mode"],
                    school_email=values["school_email"], admin_username=values["admin_username"],
                    admin_email=values["admin_email"], admin_password=values["admin_password"],
                    school_phone=values["school_phone"], admin_name=values["admin_name"],
                )
                assign_initial_trial(school=school, plan=values["trial_plan"],
                                     days=values["trial_days"], administrator=request.user)
        except ValidationError as exc:
            form.add_error(None, exc)
            return render(request, "schools/platform_create_school.html", {"form": form})
        messages.success(request, f"School '{school.name}' and its administrator were created.")
        return redirect("platform_school_detail", pk=school.pk)
    return render(request, "schools/platform_create_school.html", {"form": form})


@platform_only
def platform_school_detail(request, pk):
    school = get_object_or_404(SchoolProfile, pk=pk)
    from students.models import Student
    return render(request, "schools/platform_school_detail.html", {
        "school": school, "access": subscription_access(school),
        "plan_rules_active": enforced_school_plan(school) is not None,
        "plan_rules_global": settings.SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED,
        "student_count": Student.all_objects.filter(school_id=school.pk).count(),
        "memberships": SchoolMembership.objects.filter(school=school).select_related("user").order_by("user__username")[:50],
        "subscriptions": SchoolSubscription.objects.filter(school=school).select_related("plan").order_by("-starts_on", "-pk")[:30],
        "payments": SchoolSubscriptionPayment.objects.filter(school=school).select_related("subscription__plan")[:30],
    })


@require_POST
@platform_only
def platform_subscription_enforcement(request, pk):
    """Opt an existing contract into/out of plan gating without renewing it."""
    action = request.POST.get("action")
    if action not in ("enable", "disable"):
        return HttpResponseForbidden("Invalid subscription access action.")
    with transaction.atomic():
        school = get_object_or_404(SchoolProfile.objects.select_for_update(), pk=pk)
        subscription = (SchoolSubscription.objects.filter(school=school)
                        .order_by("-starts_on", "-pk").first())
        if subscription is None:
            messages.error(request, "Assign a subscription to this school first.")
            return redirect("platform_school_detail", pk=school.pk)
        subscription.enforce_plan_features = action == "enable"
        subscription.save(update_fields=["enforce_plan_features"])
    messages.success(request, "School plan restrictions activated." if action == "enable"
                     else "School plan restrictions paused. All school records remain intact.")
    return redirect("platform_school_detail", pk=school.pk)


@platform_only
def platform_plans(request):
    return render(request, "schools/platform_plans.html", {
        "plans": plan_catalog(),
    })


@platform_only
def platform_plan_edit(request, pk=None):
    plan = get_object_or_404(SubscriptionPlan, pk=pk) if pk else None
    form = PlatformPlanForm(request.POST or None, instance=plan)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Subscription plan saved. No payment was collected.")
        return redirect("platform_plans")
    return render(request, "schools/platform_form.html", {
        "form": form, "heading": "Edit plan" if plan else "Create subscription plan",
        "description": "Plans configure limits and features. This screen does not charge schools.",
        "cancel_url": "platform_plans",
    })


@platform_only
def platform_subscription_create(request, pk):
    school = get_object_or_404(SchoolProfile, pk=pk)
    form = PlatformSubscriptionForm(request.POST or None, initial={"starts_on": timezone.localdate(), "grace_days": 7})
    if request.method == "POST" and form.is_valid():
        sub = form.save(commit=False)
        if sub.starts_on > timezone.localdate():
            form.add_error("starts_on", "Start date cannot be in the future; future renewals are not active yet.")
        else:
            with transaction.atomic():
                # Serializes renewals for this school; historical rows are kept.
                SchoolProfile.objects.select_for_update().get(pk=school.pk)
                SchoolSubscription.objects.filter(school=school, status__in=["trial", "active", "past_due"]).update(status="replaced")
                sub.school = school
                sub.created_by = request.user
                # Enforce the selected plan only for this school. Existing
                # subscriptions are left unchanged during migration.
                sub.enforce_plan_features = True
                sub.quoted_amount = (0 if sub.status == "trial" else (
                    form.cleaned_data["quoted_amount"] if sub.plan.requires_quote else
                    sub.plan.annual_price if sub.billing_cycle == "annual" else sub.plan.monthly_price
                ))
                sub.save()
            messages.success(request, "Subscription recorded. No online payment was made.")
            return redirect("platform_school_detail", pk=school.pk)
    return render(request, "schools/platform_form.html", {
        "form": form, "heading": f"Subscription · {school.name}",
        "description": "Choose a monthly or discounted annual term. No online charges are triggered.",
        "show_plan_prices": True, "available_plans": plan_catalog().filter(is_active=True),
        "cancel_url": "platform_school_detail", "school_pk": school.pk,
    })


@platform_only
def platform_payment_create(request, pk):
    school = get_object_or_404(SchoolProfile, pk=pk)
    form = PlatformSubscriptionPaymentForm(request.POST or None, school=school, initial={"paid_on": timezone.localdate()})
    if request.method == "POST" and form.is_valid():
        payment = form.save(commit=False)
        payment.school = school
        payment.recorded_by = request.user
        payment.save()
        messages.success(request, "Manual payment entry recorded. Verify the bank/mobile-money receipt separately.")
        return redirect("platform_school_detail", pk=school.pk)
    return render(request, "schools/platform_form.html", {
        "form": form, "heading": f"Record subscription payment · {school.name}",
        "description": "For verified offline payments only. This form never collects or transfers money.",
        "cancel_url": "platform_school_detail", "school_pk": school.pk,
    })


@require_POST
@platform_only
def platform_school_status(request, pk):
    school = get_object_or_404(SchoolProfile, pk=pk)
    if request.POST.get("confirm_name", "").strip() != school.name:
        messages.error(request, "Enter the exact school name to confirm the status change.")
        return redirect("platform_school_detail", pk=pk)
    action = request.POST.get("action")
    if action not in ("activate", "suspend"):
        return HttpResponseForbidden("Invalid school status action.")
    school.is_active = action == "activate"
    school.save(update_fields=["is_active"])
    messages.success(request, "School account status updated. All records were preserved.")
    return redirect("platform_school_detail", pk=pk)


@platform_only
def platform_applications(request):
    status = request.GET.get("status", "pending")
    if status not in ("pending", "approved", "declined", "all"):
        status = "pending"
    query = request.GET.get("q", "").strip()[:100]
    all_applications = SchoolApplication.objects.all()
    applications = all_applications.select_related("linked_school")
    if status != "all":
        applications = applications.filter(status=status)
    if query:
        applications = applications.filter(
            Q(school_name__icontains=query) | Q(school_email__icontains=query)
            | Q(contact_name__icontains=query) | Q(contact_email__icontains=query)
            | Q(contact_phone__icontains=query) | Q(requested_username__icontains=query),
        )
    paginated = Paginator(applications.order_by("-created_at", "-pk"), 20).get_page(request.GET.get("page"))
    return render(request, "schools/platform_applications.html", {
        "applications": paginated, "status": status, "query": query,
        "applications_total": all_applications.count(),
        "applications_pending": all_applications.filter(status="pending").count(),
        "applications_approved": all_applications.filter(status="approved").count(),
        "applications_declined": all_applications.filter(status="declined").count(),
    })


@platform_only
def platform_application_review(request, pk):
    application = get_object_or_404(SchoolApplication, pk=pk)
    form = PlatformApplicationDecisionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        action = request.POST.get("action")
        if action not in ("approve", "approve_invite", "decline"):
            return HttpResponseForbidden("Invalid application decision.")
        if action == "approve" and not form.cleaned_data["admin_password"]:
            form.add_error("admin_password", "A strong temporary password is required for approval.")
        elif action in ("approve", "approve_invite") and not settings.SCHOOLLINK_MULTI_SCHOOL_ENABLED and SchoolProfile.objects.exists():
            form.add_error(None, "School creation remains disabled by the multi-school safety setting.")
        else:
            try:
                with transaction.atomic():
                    pending = SchoolApplication.objects.select_for_update().get(pk=pk)
                    if pending.status != SchoolApplication.PENDING:
                        raise ValidationError("This application has already been reviewed.")
                    if action in ("approve", "approve_invite"):
                        generated_password = (secrets.token_urlsafe(48) if action == "approve_invite"
                                              else form.cleaned_data["admin_password"])
                        school, school_admin = create_school_and_administrator(
                            name=pending.school_name, short_name=pending.short_name,
                            school_type=pending.school_type, school_mode=pending.school_mode,
                            school_email=pending.school_email, admin_username=pending.requested_username,
                            admin_email=pending.contact_email,
                            admin_password=generated_password,
                            school_phone=pending.contact_phone, admin_name=pending.contact_name,
                        )
                        if action == "approve_invite":
                            # Staff never know or send an administrator password.
                            # The emailed/copied signed link is single-use.
                            school_admin.set_unusable_password()
                            school_admin.save(update_fields=["password"])
                        school.address = ", ".join(part for part in (pending.district, pending.region) if part)
                        school.registration_number = pending.registration_number
                        school.save(update_fields=["address", "registration_number"])
                        assign_initial_trial(
                            school=school, plan=form.cleaned_data["trial_plan"],
                            days=form.cleaned_data["trial_days"], administrator=request.user,
                        )
                        pending.linked_school = school
                        pending.linked_administrator = school_admin
                        pending.status = SchoolApplication.APPROVED
                    else:
                        pending.status = SchoolApplication.DECLINED
                    pending.reviewed_by = request.user
                    pending.reviewed_at = timezone.now()
                    pending.review_note = form.cleaned_data["review_note"]
                    pending.save()
                    from .platform_notifications import queue_application_notifications
                    queue_application_notifications(pending, pending.status)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                if action == "approve_invite":
                    messages.success(request, "School approved. Copy the secure setup link below and share it privately with the verified administrator.")
                    return redirect("platform_application_review", pk=pk)
                messages.success(request, "Application reviewed. If you created a temporary password, share it securely out of band.")
                return redirect("platform_applications")
    invite_url = None
    if application.status == SchoolApplication.APPROVED and application.linked_school_id:
        administrator = application.linked_administrator or User.objects.filter(
            username=application.requested_username,
            school_memberships__school_id=application.linked_school_id,
            school_memberships__role="admin",
        ).first()
        if administrator is not None and not administrator.has_usable_password():
            invite_url = school_admin_invitation_url(request, administrator)
    return render(request, "schools/platform_application_review.html", {
        "application": application, "form": form, "invite_url": invite_url,
    })


def public_school_apply(request):
    if not getattr(settings, "SCHOOLLINK_PUBLIC_SCHOOL_APPLICATIONS_ENABLED", False):
        raise Http404("School application requests are not enabled.")
    form = PublicSchoolApplicationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        # A session-level cooldown supplements the pending-email uniqueness
        # check. Real public launch still needs edge rate limiting/CAPTCHA.
        last = request.session.get("schoollink_application_ts", 0)
        if timezone.now().timestamp() - last < 3600:
            form.add_error(None, "Please wait before submitting another school application.")
        else:
            form.save()
            request.session["schoollink_application_ts"] = int(timezone.now().timestamp())
            return render(request, "schools/public_apply_success.html")
    return render(request, "schools/public_apply.html", {"form": form})


@permission_required("school.profile.view")
def school_getting_started(request):
    """Read-only launch checklist for the selected school only."""
    from academics.models import AcademicYear, ClassLevel
    from fees.models import FeeStructure, StudentInvoice
    from students.models import ParentGuardian, Student

    school_id = request.school.pk
    parents = ParentGuardian.objects.filter(school_id=school_id)
    students = Student.objects.filter(school_id=school_id)
    access = subscription_access(request.school)
    steps = [
        {"title": "School details", "description": "Review contact details and upload the school's logo.",
         "count": 1 if request.school.phone and request.school.email else 0,
         "done": bool(request.school.phone and request.school.email), "url": "school_profile"},
        {"title": "Subscription", "description": "Confirm your plan and the trial or renewal date.",
         "count": 1 if access["subscription"] else 0,
         "done": bool(access["subscription"]), "url": "school_subscription_status"},
        {"title": "Academic calendar", "description": "Create an academic year before enrolling students.",
         "count": AcademicYear.objects.filter(school_id=school_id).count(), "url": "academic_year_list"},
        {"title": "Classes", "description": "Set up the classes and their streams.",
         "count": ClassLevel.objects.filter(school_id=school_id).count(), "url": "class_level_list"},
        {"title": "Parents", "description": "Register guardians and create their private portal logins.",
         "count": parents.count(), "url": "parent_list"},
        {"title": "Students", "description": "Admit students with class and correct primary guardian.",
         "count": students.count(), "url": "admission_list"},
        {"title": "Fee structure", "description": "Set amounts for each class and academic year.",
         "count": FeeStructure.objects.filter(school_id=school_id, is_active=True).count(), "url": "fee_structure_list"},
        {"title": "Student invoices", "description": "Generate bills and check balances before recording payments.",
         "count": StudentInvoice.objects.filter(school_id=school_id).count(), "url": "invoice_batch_create"},
    ]
    for step in steps:
        step.setdefault("done", step["count"] > 0)
    return render(request, "schools/getting_started.html", {
        "steps": steps, "completed": sum(step["done"] for step in steps),
        "total": len(steps), "linked_logins": parents.filter(user__isnull=False).count(),
        "students_without_parent_login": students.filter(parent_guardian__user__isnull=True).count(),
    })


@permission_required("school.profile.view")
def school_subscription_status(request):
    school = request.school
    from students.models import Student
    from staff.models import StaffProfile
    from django.conf import settings
    return render(request, "schools/school_subscription.html", {
        "access": subscription_access(school),
        "feature_limits_active": enforced_school_plan(school) is not None,
        "active_students": Student.all_objects.filter(school_id=school.pk, status="active").count(),
        "active_staff": StaffProfile.all_objects.filter(school_id=school.pk, status="active").count(),
        "active_branches": SchoolBranch.objects.filter(school=school, is_active=True).count(),
        "available_plans": plan_catalog().filter(is_active=True),
        "subscriptions": SchoolSubscription.objects.filter(school=school).select_related("plan").order_by("-starts_on", "-pk")[:20],
        "payments": SchoolSubscriptionPayment.objects.filter(school=school)[:20],
    })


def user_to_dict_safe(user_obj):
    if not user_obj:
        return {}

    return {
        "id": str(user_obj.pk),
        "username": user_obj.username,
        "email": user_obj.email,
        "first_name": user_obj.first_name,
        "last_name": user_obj.last_name,
        "is_active": str(user_obj.is_active),
        "is_staff": str(user_obj.is_staff),
        "is_superuser": str(user_obj.is_superuser),
        "groups": [group.name for group in user_obj.groups.all()],
        "user_permissions": [
            permission.codename for permission in user_obj.user_permissions.all()
        ],
    }


@permission_required("school.profile.view")
def school_profile(request):
    profile = request.school
    if profile is None:
        return redirect("school_select")

    if request.method == "POST":
        if not user_has_permission(request.user, "school.profile.edit"):
            messages.error(request, "You are not allowed to edit the school profile.")
            return redirect("school_profile")

        old_values = model_to_dict_safe(profile) if profile else {}

        form = SchoolProfileForm(request.POST, request.FILES, instance=profile)

        if form.is_valid():
            saved_profile = form.save()

            action = "update" if profile else "create"

            log_audit(
                request,
                action,
                obj=saved_profile,
                message=f"{'Updated' if profile else 'Created'} school profile: {saved_profile}",
                old_values=old_values,
                new_values=model_to_dict_safe(saved_profile),
            )

            messages.success(request, "School profile saved successfully.")
            return redirect("school_profile")

        messages.error(request, "Please correct the school profile form.")
    else:
        form = SchoolProfileForm(instance=profile)

    return render(request, "schools/profile.html", {
        "form": form,
        "profile": profile,
        "can_edit_profile": user_has_permission(request.user, "school.profile.edit"),
    })


@permission_required("school.branches.view")
def school_branch_list(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()

    branches = SchoolBranch.objects.filter(school=request.school)

    if query:
        branches = branches.filter(
            Q(name__icontains=query)
            | Q(code__icontains=query)
            | Q(phone__icontains=query)
            | Q(manager_name__icontains=query)
        )

    if status == "active":
        branches = branches.filter(is_active=True)

    if status == "inactive":
        branches = branches.filter(is_active=False)

    return render(request, "schools/branch_list.html", {
        "branches": branches,
        "query": query,
        "status": status,
    })


@permission_required("school.branches.manage")
def school_branch_create(request):
    if request.method == "POST":
        form = SchoolBranchForm(request.POST)

        if form.is_valid():
            branch = form.save(commit=False)
            branch.school = request.school
            branch.save()

            log_audit(
                request,
                "create",
                obj=branch,
                message=f"Created school branch: {branch}",
                new_values=model_to_dict_safe(branch),
            )

            messages.success(request, "School branch added successfully.")
            return redirect("school_branch_list")

        messages.error(request, "Please correct the branch form.")
    else:
        form = SchoolBranchForm()

    return render(request, "schools/branch_form.html", {
        "form": form,
        "title": "Add School Branch",
        "button_text": "Save Branch",
    })


@permission_required("school.branches.manage")
def school_branch_update(request, pk):
    branch = get_object_or_404(SchoolBranch, pk=pk, school=request.school)
    old_values = model_to_dict_safe(branch)

    if request.method == "POST":
        form = SchoolBranchForm(request.POST, instance=branch)

        if form.is_valid():
            updated_branch = form.save()

            log_audit(
                request,
                "update",
                obj=updated_branch,
                message=f"Updated school branch: {updated_branch}",
                old_values=old_values,
                new_values=model_to_dict_safe(updated_branch),
            )

            messages.success(request, "School branch updated successfully.")
            return redirect("school_branch_list")

        messages.error(request, "Please correct the branch form.")
    else:
        form = SchoolBranchForm(instance=branch)

    return render(request, "schools/branch_form.html", {
        "form": form,
        "title": "Edit School Branch",
        "button_text": "Update Branch",
    })


@permission_required("school.settings.manage")
def system_settings(request):
    settings_obj = SystemSetting.objects.filter(school=request.school).first()

    if request.method == "POST":
        old_values = model_to_dict_safe(settings_obj) if settings_obj else {}

        form = SystemSettingForm(request.POST, instance=settings_obj)

        if form.is_valid():
            saved_settings = form.save(commit=False)
            saved_settings.school = request.school
            saved_settings.save()

            action = "update" if settings_obj else "create"

            log_audit(
                request,
                action,
                obj=saved_settings,
                message=f"{'Updated' if settings_obj else 'Created'} system settings: {saved_settings}",
                old_values=old_values,
                new_values=model_to_dict_safe(saved_settings),
            )

            messages.success(request, "System settings saved successfully.")
            return redirect("system_settings")

        messages.error(request, "Please correct the system settings form.")
    else:
        form = SystemSettingForm(instance=settings_obj)

    return render(request, "schools/system_settings.html", {
        "form": form,
        "settings_obj": settings_obj,
    })


@permission_required("users.roles.view")
def user_permissions(request):
    query = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()

    memberships = SchoolMembership.objects.filter(
        school=request.school, user__is_superuser=False,
    ).select_related("user").order_by("user__username")

    if query:
        memberships = memberships.filter(
            Q(user__username__icontains=query)
            | Q(user__email__icontains=query)
            | Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
        )

    if status == "active":
        memberships = memberships.filter(is_active=True)

    if status == "inactive":
        memberships = memberships.filter(is_active=False)

    return render(request, "schools/user_permissions.html", {
        "memberships": memberships,
        "query": query,
        "status": status,
    })


@permission_required("users.roles.manage")
def user_permission_update(request, pk):
    membership = get_object_or_404(
        SchoolMembership.objects.select_related("user").filter(school=request.school, user__is_superuser=False),
        user_id=pk,
    )
    user_obj = membership.user
    old_values = {"school_id": str(request.school.pk), "role": membership.role, "is_active": str(membership.is_active)}

    if request.method == "POST":
        form = UserPermissionForm(request.POST, instance=membership)

        if form.is_valid():
            updated_membership = form.save()

            log_audit(
                request,
                "update",
                app_label="accounts",
                model_name="schoolmembership",
                object_id=str(updated_membership.pk),
                object_repr=user_obj.username,
                message=f"Updated school membership for: {user_obj.username}",
                old_values=old_values,
                new_values={"school_id": str(request.school.pk), "role": updated_membership.role, "is_active": str(updated_membership.is_active)},
            )

            messages.success(request, "User permissions updated successfully.")
            return redirect("user_permissions")

        messages.error(request, "Please correct the permission form.")
    else:
        form = UserPermissionForm(instance=membership)

    return render(request, "schools/user_permission_form.html", {
        "form": form,
        "user_obj": user_obj,
    })
