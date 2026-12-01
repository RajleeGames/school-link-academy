"""Per-request ownership checks for Django form relationship fields.

Django builds ModelForm FK querysets at import time. A tenant-aware manager
alone cannot secure those already-created querysets, so each form instance
must explicitly limit its relationship choices to the active school.
"""

from django import forms

from .money import GroupedMoneyModelFormMixin
from .tenancy import current_school_id, in_school_request


class TenantModelForm(GroupedMoneyModelFormMixin, forms.ModelForm):
    """Limit every school-owned FK and M2M input to the selected school."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not in_school_request():
            return

        selected = current_school_id()
        for field in self.fields.values():
            if not isinstance(field, (forms.ModelChoiceField, forms.ModelMultipleChoiceField)):
                continue
            related_model = field.queryset.model
            if not any(model_field.name == "school" for model_field in related_model._meta.fields):
                continue
            # Preserve existing ordering, filters, limit_choices_to and any
            # intentionally empty queryset, but always add school ownership.
            field.queryset = (
                field.queryset.filter(school_id=selected)
                if selected is not None else field.queryset.none()
            )
