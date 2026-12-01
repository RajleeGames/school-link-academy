# accounts/context_processors.py

from .permissions import get_role_permissions, get_user_role, user_has_permission


def account_permissions_context(request):
    user = getattr(request, "user", None)

    role = get_user_role(user)
    permissions = get_role_permissions(role)
    sidebar_display_name = ""
    if user and user.is_authenticated:
        sidebar_display_name = user.get_full_name().strip() or user.get_username()
    # An administrator may have every permission, but is not necessarily a
    # guardian. Only show private parent links to a linked parent in the
    # current school; this must not be inferred from role permissions alone.
    school = getattr(request, "school", None)
    has_linked_parent_profile = False
    if role == "parent" and school is not None and user and user.is_authenticated:
        from students.models import ParentGuardian

        guardian_name = ParentGuardian.objects.filter(
            school_id=school.pk, user_id=user.pk,
        ).values_list("full_name", flat=True).first()
        has_linked_parent_profile = guardian_name is not None
        if guardian_name and guardian_name.strip():
            sidebar_display_name = guardian_name.strip()

    return {
        "current_user_role": role,
        "current_user_permissions": permissions,
        "has_linked_parent_profile": has_linked_parent_profile,
        "sidebar_display_name": sidebar_display_name,
        "can": lambda code: user_has_permission(user, code),
    }
