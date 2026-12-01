"""Reject cross-school M2M writes, including calls outside HTML forms."""

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db.models.signals import m2m_changed

from .tenancy import current_school_id, in_school_request


def verify_tenant_many_to_many(sender, instance, action, reverse, model, pk_set, using, **kwargs):
    if action != "pre_add" or not pk_set:
        return
    owner = getattr(instance, "school_id", None)
    if owner is None:
        raise PermissionDenied("Choose a school before linking school records.")
    if in_school_request() and owner != current_school_id():
        raise PermissionDenied("You cannot update relationships in another school.")
    related_schools = set(
        model._base_manager.using(using).filter(pk__in=pk_set).values_list("school_id", flat=True)
    )
    if related_schools != {owner}:
        raise PermissionDenied("Related records must belong to the same school.")


def register_school_relationship_guards():
    """Register once for every scoped-to-scoped M2M field in the application."""
    for owning_model in apps.get_models():
        if not any(field.name == "school" for field in owning_model._meta.fields):
            continue
        for field in owning_model._meta.local_many_to_many:
            target = field.remote_field.model
            if not any(part.name == "school" for part in target._meta.fields):
                continue
            m2m_changed.connect(
                verify_tenant_many_to_many,
                sender=field.remote_field.through,
                dispatch_uid=f"schoollink_tenant_m2m_{owning_model._meta.label_lower}_{field.name}",
                weak=False,
            )
