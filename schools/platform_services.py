"""Platform-owned onboarding and subscription access decisions.

No online charge, email, SMS or school-data export occurs in these functions.
"""

import calendar
import secrets
from datetime import date, timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import SchoolMembership

from .models import SchoolBranch, SchoolProfile, SchoolSubscription, SystemSetting


@transaction.atomic
def create_school_and_administrator(*, name, short_name, school_type, school_mode,
                                    school_email, admin_username, admin_email,
                                    admin_password, school_phone="", admin_name=""):
    """One atomic school+admin+membership write; preserves all legacy records."""
    if not settings.SCHOOLLINK_MULTI_SCHOOL_ENABLED and SchoolProfile.objects.exists():
        raise ValidationError("Multi-school onboarding is disabled until the isolation audit is complete.")
    # Django's existing User.username is global.  Two schools may both ask for
    # "admin", so retain the requested name when available and allocate a
    # private unique account username when it is already occupied.  Login by
    # verified phone/email is independent of this internal account handle.
    chosen_username = admin_username
    if User.objects.filter(username__iexact=chosen_username).exists():
        chosen_username = f"school_admin_{secrets.token_hex(8)}"
    school = SchoolProfile.objects.create(
        name=name, short_name=short_name, school_type=school_type,
        school_mode=school_mode, email=school_email, phone=school_phone,
    )
    administrator = User.objects.create_user(
        username=chosen_username, email=admin_email,
        password=admin_password, is_active=True, first_name=admin_name.strip()[:150],
    )
    profile = administrator.account_profile
    profile.role = "admin"
    profile.must_change_password = True
    profile.save(update_fields=["role", "must_change_password"])
    SchoolMembership.objects.update_or_create(
        school=school, user=administrator,
        defaults={"role": "admin", "is_active": True},
    )
    SystemSetting.objects.create(school=school)
    # Shared SMS sender is configured ONCE by WorldLink.  Each new school gets
    # its own disabled account with zero credits; no unapproved live messages.
    from communications.models import SchoolSMSConfiguration
    central_sender = settings.SCHOOLLINK_DEFAULT_SMS_SENDER
    SchoolSMSConfiguration.objects.create(
        school=school, requested_sender=central_sender,
        approved_sender=(central_sender if settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED else ""),
        is_sender_approved=settings.SCHOOLLINK_DEFAULT_SMS_SENDER_APPROVED,
        sending_enabled=False, available_credits=0,
    )
    SchoolBranch.objects.create(
        school=school, name="Main Campus", code="MAIN", is_main_branch=True,
    )
    return school, administrator


def assign_initial_trial(*, school, plan, days, administrator):
    """Create an optional, explicitly selected trial during new-school onboarding.

    Must be called inside the school-creation transaction so a failed trial
    never leaves a partially onboarded school behind.
    """
    if plan is None:
        return None
    if not plan.is_active or not 1 <= days <= 90:
        raise ValidationError("Select an active plan and a trial period of 1–90 days.")
    today = timezone.localdate()
    return SchoolSubscription.objects.create(
        school=school, plan=plan, billing_cycle="monthly", quoted_amount=0,
        enforce_plan_features=True, status="trial", starts_on=today,
        ends_on=today + timedelta(days=days - 1), grace_days=0,
        notes="Initial school onboarding trial", created_by=administrator,
    )


def latest_subscription(school):
    return (SchoolSubscription.objects.filter(school=school)
            .select_related("plan").order_by("-starts_on", "-pk").first())


def last_day_of_billing_period(starts_on, billing_cycle):
    """Inclusive expiry; 31 January monthly renewals cannot fail in February."""
    if billing_cycle not in ("monthly", "annual"):
        raise ValidationError("Unsupported billing cycle.")
    months = 12 if billing_cycle == "annual" else 1
    month_index = starts_on.year * 12 + starts_on.month - 1 + months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    next_start = date(year, month, min(starts_on.day, calendar.monthrange(year, month)[1]))
    return next_start - timedelta(days=1)


# Existing parents' records, results, balances, notices and requests remain
# available on every plan. Only optional operational modules are gated.
OPTIONAL_MODULES = {
    "homework": "includes_homework",
    "library": "includes_library",
    "inventory": "includes_inventory",
    "hostel": "includes_hostel",
    "transport": "includes_transport",
    "discipline": "includes_discipline",
    "payroll": "includes_payroll",
    "sms": "includes_parent_sms",
    "advanced_reports": "includes_advanced_reports",
}


def school_plan(school):
    sub = latest_subscription(school)
    return sub.plan if sub else None


def enforced_school_plan(school):
    """Only the selected school's opted-in subscription controls modules.

    The global switch remains an emergency rollout override for older installs;
    schools without a contract always retain legacy module access.
    """
    if school is None:
        return None
    subscription = latest_subscription(school)
    if subscription and (subscription.enforce_plan_features or
                         getattr(settings, "SCHOOLLINK_PLAN_FEATURE_ENFORCEMENT_ENABLED", False)):
        return subscription.plan
    return None


def subscription_rules_enforced(school):
    """Whether expiry/write restrictions are active for this school."""
    if school is None:
        return False
    subscription = latest_subscription(school)
    return bool(getattr(settings, "SCHOOLLINK_SUBSCRIPTION_ENFORCEMENT_ENABLED", False) or
                (subscription and subscription.enforce_plan_features))


def feature_enabled(school, module):
    """Legacy schools and safe-mode deployments retain their existing access."""
    plan = enforced_school_plan(school)
    field = OPTIONAL_MODULES.get(module)
    return True if plan is None or field is None else bool(getattr(plan, field))


def feature_for_path(path):
    # Exports are the advanced-report add-on; ordinary school reports stay
    # available on every plan. Check this before broad route prefixes.
    if path.startswith(("/reports/", "/exams/")) and "/export/" in path:
        return "advanced_reports"
    for prefix, module in (
        ("/homework/", "homework"), ("/library/", "library"),
        ("/inventory/", "inventory"), ("/hostel/", "hostel"),
        ("/transport/", "transport"), ("/discipline/", "discipline"),
        ("/payroll/", "payroll"), ("/communications/", "sms"),
        ("/parent-portal/homework/", "homework"),
    ):
        if path.startswith(prefix):
            return module
    return None


def capacity_reached(school, kind):
    """Count only active records in this school, never another tenant's."""
    plan = enforced_school_plan(school)
    if not plan:
        return False
    limit = getattr(plan, f"{kind}_limit", None)
    if limit is None:
        return False
    if kind == "student":
        from students.models import Student
        count = Student.all_objects.filter(school_id=school.pk, status="active").count()
    elif kind == "staff":
        from staff.models import StaffProfile
        count = StaffProfile.all_objects.filter(school_id=school.pk, status="active").count()
    elif kind == "branch":
        from .models import SchoolBranch
        count = SchoolBranch.objects.filter(school_id=school.pk, is_active=True).count()
    else:
        raise ValueError("Unknown subscription capacity type")
    return count >= limit


def validate_capacity_activation(instance, kind, active_value):
    """Defend ordinary model saves as well as web forms against quota bypasses."""
    from .tenancy import current_school_id

    school_id = instance.school_id or current_school_id()
    if not school_id:
        return
    status_field = "is_active" if kind == "branch" else "status"
    if getattr(instance, status_field) != active_value:
        return
    previous = None
    if instance.pk:
        manager = getattr(type(instance), "all_objects", type(instance).objects)
        previous = manager.filter(pk=instance.pk, school_id=school_id).values_list(status_field, flat=True).first()
    if previous == active_value:
        return
    from .models import SchoolProfile

    school = SchoolProfile.objects.filter(pk=school_id).first()
    if school and capacity_reached(school, kind):
        raise ValidationError(f"Active {kind} capacity reached for this subscription. Request a plan upgrade.")


def subscription_access(school, *, today=None):
    """Non-destructive classification; no subscription on legacy data is allowed.

    Writes are only blocked when the independent enforcement setting is ON.
    """
    today = today or timezone.localdate()
    subscription = latest_subscription(school)
    if subscription is None:
        return {"state": "legacy", "subscription": None, "days_remaining": None}
    if subscription.status == "expired":
        state = "read_only"
    elif subscription.ends_on is None:
        state = "read_only" if subscription.status == "cancelled" else "active"
    elif today > subscription.ends_on + timedelta(days=subscription.grace_days):
        state = "read_only"
    elif today > subscription.ends_on:
        state = "grace"
    elif subscription.status == "cancelled":
        state = "active"  # Cancellation effective at end of paid period.
    else:
        state = "active"
    remaining = (subscription.ends_on - today).days if subscription.ends_on else None
    return {"state": state, "subscription": subscription, "days_remaining": remaining}
