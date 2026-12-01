"""Comma-friendly TZS form inputs without changing stored Decimal values.

Only monetary model fields (DecimalField with ten or more total digits) are
upgraded. Short decimal fields such as exam marks and grade points are left
untouched, as are integer quantities and years.
"""

import re

from django import forms
from django.core.exceptions import FieldDoesNotExist
from django.db import models


GROUPED_MONEY_RE = re.compile(r"^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?$")


def normalize_grouped_money(value):
    """Accept properly grouped input; leave malformed numbers for validation.

    Examples: 1,250,000 -> 1250000; 1,250.50 -> 1250.50.
    Invalid grouping such as 12,34 is deliberately never silently reinterpreted.
    """
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if "," in stripped and GROUPED_MONEY_RE.fullmatch(stripped):
        return stripped.replace(",", "")
    return stripped


class GroupedMoneyModelFormMixin:
    """Present money with commas and safely normalize it before DecimalField validation."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        money_names = []
        model = self._meta.model
        for name, field in self.fields.items():
            try:
                model_field = model._meta.get_field(name)
            except (FieldDoesNotExist, LookupError, AttributeError):
                continue
            if not (
                isinstance(model_field, models.DecimalField)
                and model_field.max_digits >= 10
                and isinstance(field, forms.DecimalField)
                and isinstance(field.widget, (forms.NumberInput, forms.TextInput))
            ):
                continue
            money_names.append(name)
            attrs = field.widget.attrs.copy()
            attrs.pop("step", None)
            attrs["inputmode"] = "decimal"
            attrs["data-money-input"] = "true"
            attrs.setdefault("autocomplete", "off")
            field.widget = forms.TextInput(attrs=attrs)

        if self.is_bound and money_names:
            data = self.data.copy()
            for name in money_names:
                field_key = self.add_prefix(name)
                if field_key in data:
                    data[field_key] = normalize_grouped_money(data[field_key])
            self.data = data
