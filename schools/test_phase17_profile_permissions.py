"""School administrators may edit only their selected school's identity."""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import SchoolMembership
from schools.models import SchoolProfile


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class SchoolProfilePermissionTests(TestCase):
    def setUp(self):
        self.mudio = SchoolProfile.objects.create(name="Mudio School", is_active=True)
        self.other_school = SchoolProfile.objects.create(name="Another School", is_active=True)
        self.admin = User.objects.create_user("mudio_admin", password="SecureSchoolPassword!123")
        self.viewer = User.objects.create_user("mudio_head_teacher", password="SecureSchoolPassword!123")
        self.other_admin = User.objects.create_user("another_admin", password="SecureSchoolPassword!123")
        SchoolMembership.objects.update_or_create(
            school=self.mudio, user=self.admin,
            defaults={"role": "admin", "is_active": True},
        )
        SchoolMembership.objects.update_or_create(
            school=self.mudio, user=self.viewer,
            defaults={"role": "head_teacher", "is_active": True},
        )
        SchoolMembership.objects.update_or_create(
            school=self.other_school, user=self.other_admin,
            defaults={"role": "admin", "is_active": True},
        )

    def profile_data(self, **updates):
        data = {
            "name": "Mudio School Updated", "short_name": "MUDIO", "school_type": "primary",
            "school_mode": "day", "phone": "+255712345678", "email": "office@mudio.example",
            "currency": "TZS", "is_active": "",
        }
        data.update(updates)
        return data

    def test_school_admin_can_edit_own_profile_without_platform_superuser(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("school_profile"))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["can_edit_profile"])
        self.assertContains(page, "Save School Profile")
        response = self.client.post(reverse("school_profile"), self.profile_data())
        self.assertEqual(response.status_code, 302)
        self.mudio.refresh_from_db()
        self.assertEqual(self.mudio.name, "Mudio School Updated")
        self.assertEqual(self.mudio.phone, "+255712345678")
        # A school administrator cannot use the profile form to suspend the school.
        self.assertTrue(self.mudio.is_active)
        self.other_school.refresh_from_db()
        self.assertEqual(self.other_school.name, "Another School")

    def test_head_teacher_can_view_but_not_save(self):
        self.client.force_login(self.viewer)
        page = self.client.get(reverse("school_profile"))
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["can_edit_profile"])
        self.assertNotContains(page, "Save School Profile")
        response = self.client.post(reverse("school_profile"), self.profile_data())
        self.assertEqual(response.status_code, 302)
        self.mudio.refresh_from_db()
        self.assertEqual(self.mudio.name, "Mudio School")

    def test_other_school_admin_cannot_change_mudio_profile(self):
        self.client.force_login(self.other_admin)
        response = self.client.post(reverse("school_profile"), self.profile_data(name="Other Updated"))
        self.assertEqual(response.status_code, 302)
        self.other_school.refresh_from_db()
        self.mudio.refresh_from_db()
        self.assertEqual(self.other_school.name, "Other Updated")
        self.assertEqual(self.mudio.name, "Mudio School")
