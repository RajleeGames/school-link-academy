"""Phase 16: platform onboarding remains private and paginated."""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from schools.models import SchoolApplication


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class ApplicationQueueTests(TestCase):
    def test_search_filter_and_pagination(self):
        platform = User.objects.create_superuser(
            username="platform_queue", email="platform@example.test", password="long-test-password",
        )
        for index in range(47):
            SchoolApplication.objects.create(
                school_name=f"New School {index:03d}", school_type="secondary", school_mode="day",
                school_email=f"school{index}@example.test", contact_name=f"Applicant {index}",
                contact_email=f"app{index}@example.test", contact_phone="0712345678",
                requested_username=f"admin_{index}",
                status="approved" if index == 0 else "declined" if index == 1 else "pending",
            )
        url = reverse("platform_applications")
        self.client.force_login(platform)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["applications_pending"], 45)
        self.assertEqual(response.context["applications_total"], 47)
        self.assertEqual(len(response.context["applications"]), 20)
        last_page = self.client.get(url + "?page=3")
        self.assertEqual(len(last_page.context["applications"]), 5)
        approved = self.client.get(url + "?status=approved")
        self.assertEqual(approved.context["applications"].paginator.count, 1)
        searched = self.client.get(url + "?status=all&q=New+School+046")
        self.assertEqual(searched.context["applications"].paginator.count, 1)
        self.assertContains(searched, "New School 046")
        self.assertNotContains(searched, "New School 045")
