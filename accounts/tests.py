from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from schools.models import SchoolProfile

from .models import SchoolMembership


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=False)
class SingleSchoolSafetyTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="Legacy Academy", short_name="LA")
        self.user = User.objects.create_user("teacher1", password="safe-password-123")
        self.client.force_login(self.user)

    def test_new_account_gets_original_school_membership(self):
        member = SchoolMembership.objects.get(user=self.user)
        self.assertEqual(member.school, self.school)
        self.assertEqual(member.role, "support_staff")

    def test_existing_user_is_attached_when_first_school_is_created(self):
        early = User.objects.create_user("early", password="safe-password-123")
        self.assertTrue(SchoolMembership.objects.filter(user=early, school=self.school).exists())

    def test_legacy_role_edits_keep_membership_role_in_sync(self):
        profile = self.user.account_profile
        profile.role = "teacher"
        profile.save()
        self.assertEqual(SchoolMembership.objects.get(user=self.user).role, "teacher")

    def test_inactive_membership_is_denied(self):
        SchoolMembership.objects.filter(user=self.user).update(is_active=False)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 403)

    def test_second_school_blocks_all_legacy_data_views(self):
        SchoolProfile.objects.create(name="Not Yet Isolated")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 503)
        self.assertEqual(self.client.get(reverse("school_branch_list")).status_code, 503)

    def test_login_page_remains_available_in_safe_mode(self):
        SchoolProfile.objects.create(name="Not Yet Isolated")
        self.assertEqual(self.client.get(reverse("login")).status_code, 200)

    def test_login_keeps_platform_crest_separate_from_school_logo(self):
        self.school.logo = "schools/logos/legacy-academy.png"
        self.school.save()
        page = self.client.get(reverse("login"))
        self.assertContains(page, "school-link-academy-logo.png")
        self.assertNotContains(page, "legacy-academy.png")

    def test_english_swahili_toggle_is_present_on_login(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, 'name="language" value="en"')
        self.assertContains(page, 'name="language" value="sw"')
        self.assertContains(page, "flag-gb.svg")
        self.assertContains(page, "flag-tz.svg")
        self.assertNotContains(page, "🇬🇧")

    def test_login_uses_real_classroom_photo(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, "classroom-students.jpg")

    def test_swahili_login_renders_translated_copy(self):
        with translation.override("sw"):
            page = self.client.get(reverse("login"), HTTP_ACCEPT_LANGUAGE="sw")
        self.assertContains(page, "Karibu tena")

    def test_school_print_header_uses_uploaded_logo(self):
        from django.template.loader import render_to_string

        self.school.logo = "schools/logos/legacy-academy.png"
        self.school.save()
        html = render_to_string("base/_print_school_header.html", {
            "school_profile_global": self.school,
        })
        self.assertIn("Legacy Academy", html)
        self.assertIn("legacy-academy.png", html)

    def test_login_has_loading_indicator(self):
        page = self.client.get(reverse("login"))
        self.assertContains(page, "sl-submit-spinner")
        self.assertContains(page, "schoolLinkSignIn")
        self.assertContains(page, "classroom-students.jpg")

    def test_premium_theme_control_uses_switch_not_emoji(self):
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, 'role="switch"')
        self.assertContains(page, "sl-theme-track")
        self.assertNotContains(page, "🌙")
        self.assertNotContains(page, "☀️")

    def test_swahili_dashboard_kpis_are_fully_localized(self):
        from django.utils.translation import gettext as _

        with translation.override("sw"):
            self.assertEqual(_("This Month Income"), "Mapato ya Mwezi Huu")
            self.assertEqual(_("This Month Expenses"), "Matumizi ya Mwezi Huu")
            self.assertEqual(_("Income vs Expenses"), "Mapato dhidi ya Matumizi")
            self.assertEqual(_("Month Net Cash"), "Fedha Halisi za Mwezi")
            self.assertEqual(_("Search invoice, student, admission no"), "Tafuta ankara, mwanafunzi au namba ya usajili")

    def test_all_legacy_templates_compile_with_translation_tags(self):
        from pathlib import Path
        from django.conf import settings
        from django.template.loader import get_template

        template_dir = Path(settings.BASE_DIR) / "templates"
        for template in template_dir.rglob("*.html"):
            with self.subTest(template=template.name):
                get_template(str(template.relative_to(template_dir)))
