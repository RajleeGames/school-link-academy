from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver

from schools.models import SchoolProfile
from schools.tenancy import current_school_id

from .models import SchoolMembership, UserProfile


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        role = "admin" if instance.is_superuser else "support_staff"

        UserProfile.objects.create(
            user=instance,
            role=role,
            is_active_profile=True
        )


@receiver(post_save, sender=User)
def save_user_profile(sender, instance, **kwargs):
    if hasattr(instance, "account_profile"):
        instance.account_profile.save()


@receiver(post_save, sender=UserProfile)
def sync_legacy_single_school_membership(sender, instance, **kwargs):
    """New accounts belong to the selected school; legacy single-school still works."""
    selected = current_school_id()
    if selected is not None:
        SchoolMembership.objects.update_or_create(
            school_id=selected, user=instance.user,
            defaults={"role": instance.role, "is_active": instance.is_active_profile},
        )
        return
    schools = list(SchoolProfile.objects.all()[:2])
    if len(schools) != 1:
        return
    SchoolMembership.objects.update_or_create(
        school=schools[0], user=instance.user,
        defaults={"role": instance.role, "is_active": instance.is_active_profile},
    )


@receiver(post_save, sender=SchoolProfile)
def attach_existing_users_to_first_school(sender, instance, created, **kwargs):
    if not created or SchoolProfile.objects.count() != 1:
        return
    # Only onboarding the original school; multiple schools must await isolation.
    for profile in UserProfile.objects.select_related("user").iterator():
        SchoolMembership.objects.get_or_create(
            school=instance, user=profile.user,
            defaults={"role": profile.role, "is_active": profile.is_active_profile},
        )
