"""Phase 15: school-only subscription badge and per-school WorldLink help desk."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import SchoolMembership
from schools.models import (
    PlatformSupportContact, SchoolProfile, SchoolSubscription,
    SchoolSupportReply, SchoolSupportTicket, SubscriptionPlan,
)
from students.models import ParentGuardian


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class SchoolHelpAndCountdownTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.school_a = SchoolProfile.objects.create(name="Brookfield Academy")
        self.school_b = SchoolProfile.objects.create(name="Eastern School")
        self.admin_a = User.objects.create_user("brook_admin", password="StrongPassword123!")
        self.admin_b = User.objects.create_user("east_admin", password="StrongPassword123!")
        self.teacher_a = User.objects.create_user("brook_teacher", password="StrongPassword123!")
        self.parent_a = User.objects.create_user("brook_parent", password="StrongPassword123!")
        self.owner = User.objects.create_superuser("worldlink_owner", "owner@example.com", "StrongPassword123!")
        for school, user, role in (
            (self.school_a, self.admin_a, "admin"),
            (self.school_b, self.admin_b, "admin"),
            (self.school_a, self.teacher_a, "teacher"),
            (self.school_a, self.parent_a, "parent"),
        ):
            SchoolMembership.objects.create(school=school, user=user, role=role)
        ParentGuardian.objects.create(school=self.school_a, full_name="Guardian", user=self.parent_a)
        self.plan = SubscriptionPlan.objects.create(code="starter", name="Starter", monthly_price="49000")

    def subscription(self, remaining, status="active"):
        return SchoolSubscription.objects.create(
            school=self.school_a, plan=self.plan, status=status,
            starts_on=self.today - timedelta(days=20),
            ends_on=self.today + timedelta(days=remaining),
            grace_days=7, enforce_plan_features=True,
        )

    def test_staff_see_exact_countdown_but_parent_never_sees_plan_or_help(self):
        self.subscription(8)
        self.client.force_login(self.admin_a)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "8 days left")
        self.assertContains(page, "sl-plan-indicator-normal")
        self.assertContains(page, reverse("school_help_center"))
        self.client.force_login(self.teacher_a)
        page = self.client.get(reverse("dashboard"))
        self.assertContains(page, "8 days left")
        self.assertNotContains(page, reverse("school_help_center"))
        self.client.force_login(self.parent_a)
        page = self.client.get(reverse("parent_portal_home"))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "sl-plan-indicator")
        self.assertNotContains(page, "8 days left")
        self.assertNotContains(page, reverse("school_help_center"))

    def test_seven_days_today_grace_and_expired_badges(self):
        subscription = self.subscription(7)
        self.client.force_login(self.admin_a)
        warning_page = self.client.get(reverse("dashboard"))
        self.assertContains(warning_page, "sl-plan-indicator-warning")
        self.assertContains(warning_page, "sl-topbar-subscription")
        self.assertContains(warning_page, 'class="sl-plan-clock-compact" aria-hidden="true">⚠ 7d')
        subscription.ends_on = self.today
        subscription.save(update_fields=["ends_on"])
        self.assertContains(self.client.get(reverse("dashboard")), "Expires today")
        subscription.ends_on = self.today - timedelta(days=2)
        subscription.save(update_fields=["ends_on"])
        self.assertContains(self.client.get(reverse("dashboard")), "Ended 2 days ago")
        subscription.ends_on = self.today - timedelta(days=9)
        subscription.save(update_fields=["ends_on"])
        expired_page = self.client.get(reverse("dashboard"))
        self.assertContains(expired_page, "sl-plan-indicator-expired")
        self.assertContains(expired_page, "Expired 9 days ago")

    def test_only_school_management_can_submit_help_and_school_is_server_selected(self):
        self.client.force_login(self.parent_a)
        self.assertEqual(self.client.get(reverse("school_help_center")).status_code, 403)
        self.assertEqual(self.client.post(reverse("school_help_new"), {
            "category": "technical", "subject": "Printer", "description": "Help printer"
        }).status_code, 403)
        self.client.force_login(self.teacher_a)
        self.assertEqual(self.client.get(reverse("school_help_center")).status_code, 403)
        self.client.force_login(self.admin_a)
        result = self.client.post(reverse("school_help_new"), {
            "school": self.school_b.pk, "category": "technical",
            "subject": "Receipt printer", "description": "Cannot print from the office",
        })
        ticket = SchoolSupportTicket.objects.get()
        self.assertRedirects(result, reverse("school_help_detail", args=[ticket.pk]))
        self.assertEqual(ticket.school, self.school_a)
        self.assertEqual(ticket.created_by, self.admin_a)

    def test_other_school_cannot_see_or_reply_to_private_ticket(self):
        ticket = SchoolSupportTicket.objects.create(
            school=self.school_a, created_by=self.admin_a, category="access",
            subject="Login issue", description="Cannot sign in",
        )
        self.client.force_login(self.admin_b)
        self.assertNotContains(self.client.get(reverse("school_help_center")), ticket.subject)
        self.assertEqual(self.client.get(reverse("school_help_detail", args=[ticket.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("school_help_detail", args=[ticket.pk]), {
            "message": "Test outside school"
        }).status_code, 404)
        self.assertFalse(ticket.replies.exists())

    def test_worldlink_can_reply_and_change_status_but_school_cannot(self):
        ticket = SchoolSupportTicket.objects.create(
            school=self.school_a, created_by=self.admin_a, category="subscription",
            subject="Renewal", description="How do we renew?",
        )
        platform_detail = reverse("platform_support_detail", args=[ticket.pk])
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.get(reverse("platform_support_inbox")).status_code, 403)
        self.assertEqual(self.client.post(platform_detail, {"action": "status", "status": "closed"}).status_code, 403)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("platform_support_inbox")), "Brookfield Academy")
        self.assertEqual(self.client.post(platform_detail, {"action": "reply", "message": "We can assist."}).status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "in_progress")
        self.assertTrue(SchoolSupportReply.objects.filter(ticket=ticket, from_worldlink=True).exists())
        self.assertEqual(self.client.post(platform_detail, {"action": "status", "status": "resolved"}).status_code, 302)
        self.client.force_login(self.admin_a)
        self.assertContains(self.client.get(reverse("school_help_detail", args=[ticket.pk])), "We can assist.")
        self.assertEqual(self.client.post(reverse("school_help_detail", args=[ticket.pk]), {
            "message": "Thank you"
        }).status_code, 302)
        self.assertTrue(SchoolSupportReply.objects.filter(ticket=ticket, from_worldlink=False).exists())
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "resolved")

    def test_expired_plan_can_still_submit_support_requests(self):
        self.subscription(-14, status="expired")
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.post(reverse("school_profile"), {}).status_code, 403)
        request_url = reverse("school_help_new")
        result = self.client.post(request_url, {
            "category": "subscription", "subject": "Please renew", "description": "We need access",
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(SchoolSupportTicket.objects.count(), 1)
        ticket = SchoolSupportTicket.objects.get()
        self.assertEqual(self.client.post(reverse("school_help_detail", args=[ticket.pk]), {
            "message": "We can confirm payment details."
        }).status_code, 302)
        self.assertEqual(ticket.replies.count(), 1)

    def test_worldlink_sets_official_contacts_from_private_platform_page(self):
        self.client.force_login(self.admin_a)
        self.assertEqual(self.client.post(reverse("platform_support_settings"), {
            "phone": "+255700000000", "email": "unauthorized@example.com"
        }).status_code, 403)
        self.client.force_login(self.owner)
        result = self.client.post(reverse("platform_support_settings"), {
            "phone": "+255700000000", "whatsapp": "+255700000001",
            "email": "help@example.com", "opening_hours": "Mon - Fri, 8 - 5",
            "note": "Office support",
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(PlatformSupportContact.objects.get(pk=1).phone, "+255700000000")
        self.client.force_login(self.admin_a)
        page = self.client.get(reverse("school_help_center"))
        self.assertContains(page, "+255700000000")
        self.assertContains(page, "help@example.com")
        self.assertContains(page, "https://wa.me/255700000001")
        self.client.force_login(self.parent_a)
        self.assertEqual(self.client.get(reverse("school_help_center")).status_code, 403)

    def test_no_school_contract_shows_no_countdown(self):
        self.client.force_login(self.admin_b)
        self.assertNotContains(self.client.get(reverse("dashboard")), "sl-plan-indicator")

    def test_swahili_school_countdown_is_translated(self):
        self.subscription(7)
        self.client.force_login(self.admin_a)
        response = self.client.get(reverse("dashboard"), HTTP_ACCEPT_LANGUAGE="sw")
        self.assertContains(response, "Siku 7 zimebaki")

    def test_bad_status_or_blank_message_does_not_mutate_ticket(self):
        ticket = SchoolSupportTicket.objects.create(
            school=self.school_a, created_by=self.admin_a, category="technical",
            subject="Internet", description="Intermittent"
        )
        self.client.force_login(self.owner)
        endpoint = reverse("platform_support_detail", args=[ticket.pk])
        self.assertEqual(self.client.post(endpoint, {"action": "status", "status": "invalid"}).status_code, 403)
        self.assertEqual(self.client.post(endpoint, {"action": "reply", "message": "  "}).status_code, 200)
        self.assertEqual(ticket.replies.count(), 0)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "open")

    def test_platform_can_filter_requests_for_one_exact_school(self):
        SchoolSupportTicket.objects.create(
            school=self.school_a, created_by=self.admin_a, category="technical",
            subject="Printer A", description="School A printer",
        )
        SchoolSupportTicket.objects.create(
            school=self.school_b, created_by=self.admin_b, category="technical",
            subject="Printer B", description="School B printer",
        )
        self.client.force_login(self.owner)
        result = self.client.get(reverse("platform_support_inbox"), {
            "status": "all", "school": self.school_a.pk,
        })
        self.assertContains(result, "Printer A")
        self.assertNotContains(result, "Printer B")
