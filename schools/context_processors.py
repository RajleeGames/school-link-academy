def school_profile_context(request):
    from django.conf import settings
    from accounts.permissions import get_user_role, user_has_permission
    from .platform_services import OPTIONAL_MODULES, enforced_school_plan, subscription_access
    school = getattr(request, "school", None)
    plan = enforced_school_plan(school)
    enabled = {module: bool(getattr(plan, field)) if plan else True for module, field in OPTIONAL_MODULES.items()}
    role = get_user_role(getattr(request, "user", None))
    school_staff = bool(school is not None and role and role != "parent")
    banner = None
    if school_staff:
        access = subscription_access(school)
        subscription = access["subscription"]
        if subscription:
            remaining = access["days_remaining"]
            if access["state"] == "read_only":
                urgency = "expired"
            elif access["state"] == "grace":
                urgency = "grace"
            elif remaining is None:
                urgency = "no_date"
            elif remaining == 0:
                urgency = "today"
            elif remaining < 0:
                urgency = "grace"
            elif remaining <= 7:
                urgency = "warning"
            else:
                urgency = "normal"
            banner = {
                "plan_name": subscription.plan.name,
                "billing_cycle": subscription.billing_cycle,
                "expiry": subscription.ends_on,
                "days_remaining": remaining,
                "days_since": max(0, -remaining) if remaining is not None else None,
                "urgency": urgency,
                "grace_days": subscription.grace_days,
                "status": subscription.status,
            }
    return {
        "school_profile_global": getattr(request, "school", None),
        "school_plan_features": enabled,
        "school_subscription_banner": banner,
        "school_support_visible": bool(school_staff and user_has_permission(request.user, "school.profile.view")),
        "platform_brand_name": "School Link Academy",
        "public_school_applications_enabled": settings.SCHOOLLINK_PUBLIC_SCHOOL_APPLICATIONS_ENABLED,
    }
