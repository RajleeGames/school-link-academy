"""Regression coverage for tenant-local privileges and global identities."""
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from accounts.models import SchoolMembership
from accounts.permissions import ROLE_PERMISSIONS
from schools.models import SchoolProfile
from schools.tenancy import school_context
from schools.platform_services import feature_for_path
from unittest.mock import patch


@override_settings(SCHOOLLINK_MULTI_SCHOOL_ENABLED=True, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Phase30SecurityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a=SchoolProfile.objects.create(name='Phase30 A')
        cls.b=SchoolProfile.objects.create(name='Phase30 B')
        def member(name, role, school):
            user=User.objects.create_user(name,password='Strong-Original-2026!')
            SchoolMembership.objects.update_or_create(user=user,school=school,defaults={'role':role,'is_active':True})
            return user
        cls.admin=member('phase30_admin','admin',cls.a)
        cls.secretary=member('phase30_secretary','secretary',cls.a)
        cls.parent=member('phase30_parent','parent',cls.a)
        cls.shared=member('phase30_shared','teacher',cls.a)
        SchoolMembership.objects.create(user=cls.shared,school=cls.b,role='admin',is_active=True)
        cls.local=member('phase30_local','support_staff',cls.a)
    def login(self,user):
        self.client.force_login(user)
        session=self.client.session;session['schoollink_school_id']=self.a.pk;session.save()
    def test_parent_cannot_open_legacy_role_list(self):
        self.login(self.parent)
        self.assertEqual(self.client.get(reverse('user_role_list')).status_code,403)
    def test_shared_password_reset_denied(self):
        self.login(self.admin)
        original=self.shared.password
        url=reverse('user_reset_password',args=[self.shared.pk])
        self.assertEqual(self.client.get(url).status_code,403)
        self.assertEqual(self.client.post(url,{'new_password':'New-Strong-Password-23!','confirm_password':'New-Strong-Password-23!'}).status_code,403)
        self.shared.refresh_from_db();self.assertEqual(self.shared.password,original)
    def test_secretary_cannot_reset_admin(self):
        self.login(self.secretary)
        self.assertEqual(self.client.get(reverse('user_reset_password',args=[self.admin.pk])).status_code,403)
    def test_admin_can_reset_local_password_without_changing_role(self):
        self.login(self.admin)
        url=reverse('user_reset_password',args=[self.local.pk])
        self.assertEqual(self.client.post(url,{'new_password':'New-Strong-Password-23!','confirm_password':'New-Strong-Password-23!','must_change_password':'on'}).status_code,302)
        self.local.refresh_from_db();self.assertTrue(self.local.check_password('New-Strong-Password-23!'))
        self.assertEqual(SchoolMembership.objects.get(school=self.a,user=self.local).role,'support_staff')
    def test_shared_profile_editor_is_school_specific(self):
        self.login(self.admin)
        url=reverse('user_role_update',args=[self.shared.pk])
        self.assertRedirects(self.client.get(url),reverse('user_permission_update',args=[self.shared.pk]),fetch_redirect_response=False)
        self.assertEqual(self.client.post(url,{'role':'admin','is_active_profile':'on'}).status_code,403)
        self.assertEqual(SchoolMembership.objects.get(school=self.a,user=self.shared).role,'teacher')
        self.assertEqual(SchoolMembership.objects.get(school=self.b,user=self.shared).role,'admin')
    def test_identity_save_does_not_resync_membership(self):
        with school_context(self.a.pk):
            self.shared.email='shared@example.invalid';self.shared.save(update_fields=['email'])
            profile=self.shared.account_profile;profile.phone='0712345678';profile.save(update_fields=['phone'])
        self.assertEqual(SchoolMembership.objects.get(school=self.a,user=self.shared).role,'teacher')
        self.assertEqual(SchoolMembership.objects.get(school=self.b,user=self.shared).role,'admin')
    def test_bulk_marks_requires_manage_even_for_reader(self):
        self.login(self.local)
        with patch.dict(ROLE_PERMISSIONS,{'support_staff':['results.view']}):
            url=reverse('bulk_marks_entry')
            self.assertEqual(self.client.get(url).status_code,403)
            self.assertEqual(self.client.post(url,{}).status_code,403)
    def test_exam_exports_are_advanced_reports(self):
        self.assertEqual(feature_for_path(reverse('export_results_excel')),'advanced_reports')
        self.assertEqual(feature_for_path(reverse('export_class_performance_excel')),'advanced_reports')
