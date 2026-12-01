"""Phase 17.2: in-admission guardians, emergency contacts and tenant isolation."""

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import SchoolMembership
from academics.models import ClassLevel
from audit.models import AuditLog
from schools.models import SchoolProfile
from students.forms import ParentGuardianForm
from students.models import ParentGuardian, Student


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True)
class InlineParentDuringAdmissionTests(TestCase):
    def setUp(self):
        self.school = SchoolProfile.objects.create(name="Mudio Academy")
        self.other_school = SchoolProfile.objects.create(name="Another School")
        self.admin = User.objects.create_user("mudio_admin", password="VeryStrongPassword!123")
        self.other_admin = User.objects.create_user("another_admin", password="VeryStrongPassword!123")
        SchoolMembership.objects.create(school=self.school, user=self.admin, role="admin")
        SchoolMembership.objects.create(school=self.other_school, user=self.other_admin, role="admin")
        self.cls = ClassLevel.objects.create(school=self.school, name="CLASS 1")
        self.other_cls = ClassLevel.objects.create(school=self.other_school, name="CLASS 2")
        self.quick_url = reverse("parent_create_inline")
        self.client.force_login(self.admin)

    def payload(self, **kwargs):
        details = {
            "quick-full_name": "Zainab Mushi", "quick-relationship": "mother",
            "quick-phone": "0712345678", "quick-alternative_phone": "",
            "quick-email": "zainab@test.example", "quick-occupation": "Business",
            "quick-nida_number": "19900101000000000001",
            "quick-residential_area": "Mudio Street, Moshi",
            "quick-address": "House 10, Mudio",
            "quick-emergency_contact_name": "Uncle John",
            "quick-emergency_contact_relationship": "Uncle",
            "quick-emergency_contact_phone": "0788000000",
        }
        details.update(kwargs)
        return details

    def test_student_admission_displays_inline_form_without_other_school_guardians(self):
        ParentGuardian.objects.create(school=self.other_school, full_name="Hidden Parent", phone="0700999999")
        response = self.client.get(reverse("student_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="slInlineParentForm"')
        self.assertContains(response, 'id="id_quick-nida_number"')
        self.assertContains(response, 'id="id_quick-emergency_contact_phone"')
        self.assertContains(response, 'schoollink/js/inline_parent.js')
        self.assertNotContains(response, "Hidden Parent")

    def test_inline_create_then_admit_student_assigns_only_linked_parent(self):
        response = self.client.post(self.quick_url, self.payload())
        self.assertEqual(response.status_code, 201, response.content)
        parent = ParentGuardian.objects.get(pk=response.json()["id"])
        self.assertEqual(parent.school, self.school)
        self.assertEqual(parent.nida_number, "19900101000000000001")
        self.assertEqual(parent.residential_area, "Mudio Street, Moshi")
        self.assertEqual(parent.emergency_contact_relationship, "Uncle")
        self.assertEqual(parent.emergency_contact_phone, "0788000000")
        self.assertIsNone(parent.user)
        self.assertEqual(response.json()["label"], str(parent))
        response = self.client.post(reverse("student_create"), {
            "admission_number": "MUDIO-001", "first_name": "Salma", "last_name": "Mushi",
            "gender": "female", "class_level": self.cls.pk, "parent_guardian": parent.pk,
            "boarding_status": "day", "status": "active",
        })
        self.assertEqual(response.status_code, 302, response.content)
        student = Student.objects.get(admission_number="MUDIO-001")
        self.assertEqual(student.school, self.school)
        self.assertEqual(student.parent_guardian, parent)
        self.assertEqual(student.class_level, self.cls)
        self.assertFalse(User.objects.filter(username="0788000000").exists())
        self.assertFalse(SchoolMembership.objects.filter(role="parent", school=self.school).exists())
        self.assertFalse(any("nida_number" in record.new_values for record in AuditLog.objects.filter(school=self.school)))

    def test_emergency_contact_is_optional_but_name_and_phone_must_be_paired(self):
        response = self.client.post(self.quick_url, self.payload(
            **{"quick-nida_number": "", "quick-emergency_contact_name": "",
               "quick-emergency_contact_relationship": "", "quick-emergency_contact_phone": ""},
        ))
        self.assertEqual(response.status_code, 201)
        response = self.client.post(self.quick_url, self.payload(**{"quick-emergency_contact_phone": ""}))
        self.assertEqual(response.status_code, 400)
        self.assertIn("emergency_contact_phone", response.json()["errors"])

    def test_invalid_nida_is_rejected_without_creating_a_guardian(self):
        response = self.client.post(self.quick_url, self.payload(**{"quick-nida_number": "12345"}))
        self.assertEqual(response.status_code, 400)
        self.assertIn("nida_number", response.json()["errors"])
        self.assertEqual(ParentGuardian.objects.count(), 0)

    def test_parent_edit_form_supports_optional_fields_for_existing_records(self):
        parent = ParentGuardian.objects.create(school=self.school, full_name="Existing Parent", phone="0711111111")
        self.assertEqual(self.client.get(reverse("parent_update", args=[parent.pk])).status_code, 200)
        response = self.client.post(reverse("parent_update", args=[parent.pk]), {
            "full_name": "Existing Parent", "relationship": "guardian", "phone": "0711111111",
            "nida_number": "", "residential_area": "Kibosho Village",
            "emergency_contact_name": "Sibling", "emergency_contact_phone": "0733333333",
            "emergency_contact_relationship": "Aunt",
        })
        self.assertEqual(response.status_code, 302)
        parent.refresh_from_db()
        self.assertEqual(parent.residential_area, "Kibosho Village")
        self.assertEqual(parent.emergency_contact_name, "Sibling")

    def test_post_requires_school_staff_permission_and_isolation(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.quick_url, self.payload()).status_code, 302)
        parent_user = User.objects.create_user("parent_only", password="VeryStrongPassword!123")
        SchoolMembership.objects.create(school=self.school, user=parent_user, role="parent")
        self.client.force_login(parent_user)
        self.assertEqual(self.client.post(self.quick_url, self.payload()).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.quick_url).status_code, 405)
        foreign = ParentGuardian.objects.create(school=self.other_school, full_name="Foreign", phone="0700000000")
        self.assertEqual(self.client.get(reverse("parent_update", args=[foreign.pk])).status_code, 404)
        # A forged school id is ignored; the authenticated selected school owns the row.
        response = self.client.post(self.quick_url, self.payload(**{"school": self.other_school.pk}))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ParentGuardian.objects.get(pk=response.json()["id"]).school, self.school)

    def test_ajax_request_requires_csrf_cookie_and_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(self.quick_url, self.payload()).status_code, 403)
        page = client.get(reverse("student_create"))
        self.assertEqual(page.status_code, 200)
        token = client.cookies["csrftoken"].value
        response = client.post(self.quick_url, self.payload(**{"csrfmiddlewaretoken": token}))
        self.assertEqual(response.status_code, 201)

    def test_nida_normalization_does_not_require_it_for_other_parents(self):
        form = ParentGuardianForm(self.payload(**{"quick-nida_number": "1990 0101 0000 0000 0001"}), prefix="quick")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["nida_number"], "19900101000000000001")
