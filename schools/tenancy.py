"""Request-isolated school ownership for operational records.

The scoped manager never returns another school's records during a request.
Management commands may use `all_objects` explicitly for controlled maintenance.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from django.core.exceptions import FieldDoesNotExist, PermissionDenied, ValidationError
from django.db import models


_request_is_active = ContextVar("schoollink_request_is_active", default=False)
_school_id = ContextVar("schoollink_current_school", default=None)


def current_school_id():
    return _school_id.get()


def in_school_request():
    return _request_is_active.get()


@contextmanager
def school_context(school_id):
    active_token = _request_is_active.set(True)
    school_token = _school_id.set(school_id)
    try:
        yield
    finally:
        _school_id.reset(school_token)
        _request_is_active.reset(active_token)


class SchoolScopedQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if in_school_request():
            for key in kwargs:
                field_name = key[:-3] if key.endswith("_id") else key
                try:
                    field = self.model._meta.get_field(field_name)
                except (FieldDoesNotExist, LookupError, ValueError):
                    continue
                if field.name == "school":
                    raise PermissionDenied("Bulk changes to school ownership are forbidden.")
                if field.is_relation and field.many_to_one and any(
                    part.name == "school" for part in field.remote_field.model._meta.fields
                ):
                    raise PermissionDenied("Update linked school records through model validation.")
        return super().update(**kwargs)

    def bulk_create(self, objs, **kwargs):
        if in_school_request():
            raise PermissionDenied("Bulk school record creation requires explicit tenant validation.")
        return super().bulk_create(objs, **kwargs)

    def bulk_update(self, objs, fields, **kwargs):
        if in_school_request():
            raise PermissionDenied("Bulk school record changes require explicit tenant validation.")
        return super().bulk_update(objs, fields, **kwargs)


class SchoolScopedManager(models.Manager.from_queryset(SchoolScopedQuerySet)):
    def get_queryset(self):
        queryset = super().get_queryset()
        if in_school_request():
            selected_school = current_school_id()
            return queryset.filter(school_id=selected_school) if selected_school else queryset.none()
        return queryset


class SchoolScopedModel(models.Model):
    school = models.ForeignKey(
        "schools.SchoolProfile", on_delete=models.PROTECT,
        null=True, blank=True, editable=False,
        related_name="%(app_label)s_%(class)s_records",
    )

    objects = SchoolScopedManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if in_school_request():
            selected_school = current_school_id()
            if selected_school is None:
                raise PermissionDenied("Select a school before saving school records.")
            if self.school_id is None:
                self.school_id = selected_school
            elif self.school_id != selected_school:
                raise PermissionDenied("You cannot write records belonging to another school.")
        elif self.school_id is None:
            from schools.models import SchoolProfile

            only_schools = list(SchoolProfile.objects.values_list("pk", flat=True)[:2])
            if len(only_schools) == 1:
                self.school_id = only_schools[0]
            else:
                raise ValidationError("School ownership must be provided when working outside a school request.")

        if self.pk:
            existing_school = type(self).all_objects.filter(pk=self.pk).values_list("school_id", flat=True).first()
            if existing_school is not None and existing_school != self.school_id:
                raise PermissionDenied("The school of an existing record cannot be changed.")

        # Prevent POSTs from linking a record to another school's FK object.
        for field in self._meta.fields:
            if not field.is_relation or not field.many_to_one or field.name == "school":
                continue
            related_model = field.remote_field.model
            if not any(part.name == "school" for part in related_model._meta.fields):
                continue
            related_pk = getattr(self, field.attname)
            if related_pk is None:
                continue
            related_school = related_model._base_manager.filter(pk=related_pk).values_list("school_id", flat=True).first()
            if related_school is not None and related_school != self.school_id:
                raise PermissionDenied("A linked record belongs to another school.")

        return super().save(*args, **kwargs)
