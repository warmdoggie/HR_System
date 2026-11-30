from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase, override_settings

from workforce import models
from . import test_registration


class AccountTrialTests(TestCase):
    password = test_registration.RegistrationTests.password
    signup = test_registration.RegistrationTests.signup
    application = test_registration.RegistrationTests.application
    owner = test_registration.RegistrationTests.owner
    review = test_registration.RegistrationTests.review

    def setUp(self):
        self.organization = models.Organization.objects.create(code='TRIAL', name='试用授权组织')
        self.team = models.RevenueUnit.objects.filter(is_team=True).first()

    def test_pending_correct_password_explains_review_instead_of_password_error(self):
        self.signup(username='待审核同事')
        response = self.client.post('/login/', {'username': '待审核同事', 'password': self.password})
        self.assertContains(response, '账号正在等待管理员审核')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_rejected_or_disabled_correct_password_explains_state(self):
        self.signup()
        app = self.application()
        self.owner()
        self.review(app, status='rejected', role='')
        self.client.logout()
        response = self.client.post('/login/', {'username': 'new-member', 'password': self.password})
        self.assertContains(response, '注册申请未通过审核')
        app.status, app.approved_role = 'approved', 'hrbp'
        app.save()
        response = self.client.post('/login/', {'username': 'new-member', 'password': self.password})
        self.assertContains(response, '账号已停用')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_bad_password_does_not_expose_review_status(self):
        self.signup()
        response = self.client.post('/login/', {'username': 'new-member', 'password': 'wrong-password'})
        self.assertNotContains(response, '账号正在等待管理员审核')
        self.assertNotIn('_auth_user_id', self.client.session)

    @override_settings(SHARED_TEST_DATA=False)
    def test_owner_can_approve_and_enable_individual_scoped_trial_in_one_form(self):
        self.signup(username='试用同事')
        app = self.application(username='试用同事')
        self.owner()
        response = self.client.post(f'/admin/workforce/accountapplication/{app.pk}/change/', dict(
            status='approved', approved_role='hrbp', review_note='同意试用', workspace_enabled='on',
            organizations=[self.organization.pk], teams=[self.team.pk], _save='保存'))
        self.assertEqual(response.status_code, 302)
        user = get_user_model().objects.get(pk=app.user_id)
        self.assertTrue(user.has_perm('workforce.access_workspace'))
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertFalse(user.groups.filter(permissions__codename='access_workspace').exists())
        self.assertFalse(models.Access.objects.get(user=user).salary)
        self.client.logout()
        self.assertEqual(self.client.post('/login/', {'username': '试用同事', 'password': self.password}).status_code, 302)
        self.assertRedirects(self.client.get('/'), '/companies/', fetch_redirect_response=False)
        self.assertEqual(self.client.post('/companies/switch/', {'company': 1}).status_code, 302)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/costs/').status_code, 403)
        other = models.Organization.objects.create(code='OUTSIDE', name='其他组织')
        self.assertEqual(self.client.get(f'/targets/?org={other.pk}').status_code, 403)

    def test_trial_approval_requires_explicit_scope(self):
        self.signup()
        app = self.application()
        self.owner()
        response = self.client.post(f'/admin/workforce/accountapplication/{app.pk}/change/', dict(
            status='approved', approved_role='hrbp', workspace_enabled='on', _save='保存'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '开通试用前，请至少选择一个授权组织或团队')
        app.refresh_from_db()
        self.assertEqual(app.status, 'pending')
        self.assertFalse(app.user.is_active)

    def test_role_group_cannot_silently_open_trial_during_initial_approval(self):
        self.signup()
        app = self.application()
        self.owner()
        group = Group.objects.get(name='岗位角色 · 财务')
        group.permissions.add(Permission.objects.get(codename='access_workspace'))
        response = self.review(app, role='finance')
        self.assertEqual(response.status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.status, 'pending')
        self.assertFalse(app.user.is_active)

    def approved(self):
        self.signup()
        app = self.application()
        self.owner()
        self.assertEqual(self.review(app, organizations=[self.organization], teams=[self.team]).status_code, 302)
        app.refresh_from_db()
        return app

    def access(self, app, **overrides):
        values = dict(organizations=[self.organization.pk], teams=[self.team.pk], workspace_enabled='on')
        return self.client.post(f'/admin/workforce/accountapplication/{app.pk}/access/', dict(values, **overrides))

    def test_existing_approved_account_can_enable_and_pause_trial_without_reapproval(self):
        app = self.approved()
        reviewed_at = app.reviewed_at
        self.assertEqual(self.access(app).status_code, 302)
        self.assertTrue(get_user_model().objects.get(pk=app.user_id).has_perm('workforce.access_workspace'))
        self.assertEqual(self.access(app, workspace_enabled='').status_code, 302)
        self.assertFalse(get_user_model().objects.get(pk=app.user_id).has_perm('workforce.access_workspace'))
        app.refresh_from_db()
        self.assertEqual((app.status, app.reviewed_at), ('approved', reviewed_at))
        self.assertTrue(app.user.is_active)
        self.assertEqual(models.Audit.objects.filter(action='配置账号试用权限').count(), 2)

    def test_non_owner_cannot_enable_trial_or_self_assign_scope(self):
        app = self.approved()
        self.client.force_login(app.user)
        self.assertEqual(self.access(app).status_code, 403)
        app.user.is_staff = True
        app.user.save()
        app.user.user_permissions.add(Permission.objects.get(codename='change_accountapplication'))
        self.assertEqual(self.access(app).status_code, 403)
        self.assertFalse(get_user_model().objects.get(pk=app.user_id).has_perm('workforce.access_workspace'))

    def test_pending_access_and_get_cannot_enable_trial(self):
        self.signup()
        app = self.application()
        self.owner()
        self.assertEqual(self.access(app).status_code, 403)
        self.assertFalse(get_user_model().objects.get(pk=app.user_id).is_active)

    def test_inherited_workspace_access_cannot_be_falsely_reported_as_paused(self):
        app = self.approved()
        group = Group.objects.get(name='岗位角色 · 财务')
        group.permissions.add(Permission.objects.get(codename='access_workspace'))
        self.assertEqual(self.access(app, workspace_enabled='').status_code, 200)
        self.assertTrue(get_user_model().objects.get(pk=app.user_id).has_perm('workforce.access_workspace'))

    def test_login_and_registration_preserve_safe_return_path_through_approval(self):
        self.assertContains(self.client.get('/login/?next=/targets/'), '/register/?next=%2Ftargets%2F')
        response = self.signup(next='/targets/')
        self.assertRedirects(response, '/register/submitted/?next=%2Ftargets%2F')
        self.assertContains(self.client.get(response.url), '/login/?next=%2Ftargets%2F')
        self.assertNotContains(self.client.get('/register/?next=https://evil.invalid/'), 'evil.invalid')

    def test_approved_account_can_change_own_password_even_before_trial_is_enabled(self):
        app = self.approved()
        self.client.logout()
        self.client.login(username=app.user.username, password=self.password)
        replacement = 'Changed-Trial-Test-Password-946!'
        response = self.client.post('/account/password/', dict(old_password=self.password,
            new_password1=replacement, new_password2=replacement))
        self.assertRedirects(response, '/account/password/done/')
        self.assertIn('_auth_user_id', self.client.session)
        self.assertTrue(get_user_model().objects.get(pk=app.user_id).check_password(replacement))

    def test_access_changes_require_csrf(self):
        app = self.approved()
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(get_user_model().objects.get(is_superuser=True))
        self.assertEqual(browser.post(f'/admin/workforce/accountapplication/{app.pk}/access/',
            dict(workspace_enabled='on', organizations=[self.organization.pk])).status_code, 403)
