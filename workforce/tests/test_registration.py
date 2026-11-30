from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client, TestCase, TransactionTestCase
from django.db import close_old_connections, connection
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from workforce import models


class RegistrationTests(TestCase):
    password = 'Registration-Test-Password-528!'

    def signup(self, username='new-member', role='hrbp', **extra):
        return self.client.post('/register/', dict(username=username, role=role,
            password1=self.password, password2=self.password, **extra))

    def application(self, username='new-member'):
        return models.AccountApplication.objects.get(user__username=username)

    def owner(self):
        owner = get_user_model().objects.create_superuser('review-owner', password=self.password)
        self.client.force_login(owner)
        return owner

    def review(self, application, status='approved', role='finance', organizations=(), teams=()):
        return self.client.post(f'/admin/workforce/accountapplication/{application.pk}/change/',
            dict(status=status, approved_role=role, review_note='已核对岗位',
                 organizations=[obj.pk for obj in organizations], teams=[obj.pk for obj in teams], _save='保存'))

    def test_registration_page_has_six_roles_and_login_entry(self):
        response = self.client.get('/register/')
        self.assertEqual(response.status_code, 200)
        for label in ['岗位角色', 'HRBP', 'HR 专员', '薪酬专员', '财务', '招聘专员', '财务经理']:
            self.assertContains(response, label)
        self.assertContains(self.client.get('/login/'), '/register/')

    def test_signup_is_inactive_hashed_and_cannot_self_approve_or_grant_scope(self):
        response = self.signup(status='approved', approved_role='finance_manager', is_staff='on',
                               is_superuser='on', is_active='on', organizations='1', teams='1')
        self.assertRedirects(response, '/register/submitted/')
        app = self.application()
        user = app.user
        self.assertFalse(user.is_active or user.is_staff or user.is_superuser)
        self.assertTrue(user.check_password(self.password))
        self.assertNotEqual(user.password, self.password)
        self.assertEqual((app.requested_role, app.status, app.approved_role), ('hrbp', 'pending', ''))
        self.assertFalse(user.groups.exists())
        self.assertFalse(models.Access.objects.filter(user=user).exists())
        self.assertFalse(models.RevenueTeamAccess.objects.filter(user=user).exists())
        self.assertIsNone(authenticate(username=user.username, password=self.password))

    def test_bad_role_password_and_duplicate_username_create_no_extra_accounts(self):
        for extra in [dict(role='superuser'), dict(role=''), dict(password1='12345678', password2='12345678'),
                      dict(password2='different-password')]:
            data = dict(username='invalid-member', role='hrbp', password1=self.password, password2=self.password)
            data.update(extra)
            self.assertEqual(self.client.post('/register/', data).status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username='invalid-member').exists())
        self.signup()
        self.signup()
        self.assertEqual(models.AccountApplication.objects.count(), 1)

    def test_registration_requires_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.post('/register/', dict(username='csrf-member', role='hrbp',
            password1=self.password, password2=self.password)).status_code, 403)
        self.assertFalse(get_user_model().objects.filter(username='csrf-member').exists())

    def test_owner_can_adjust_role_approve_and_assign_scope_without_auto_business_rights(self):
        self.signup(username='中文成员')
        app = self.application(username='中文成员')
        owner = self.owner()
        org = models.Organization.objects.create(code='REVIEW', name='审核组织')
        team = models.RevenueUnit.objects.filter(is_team=True).first()
        self.assertEqual(self.review(app, organizations=[org], teams=[team]).status_code, 302)
        app.refresh_from_db()
        user = app.user
        self.assertEqual((app.status, app.requested_role, app.approved_role), ('approved', 'hrbp', 'finance'))
        self.assertEqual(app.reviewed_by, owner)
        self.assertIsNotNone(app.reviewed_at)
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_staff or user.is_superuser)
        self.assertEqual(list(user.groups.values_list('name', flat=True)), ['岗位角色 · 财务'])
        self.assertFalse(user.has_perm('workforce.access_workspace'))
        self.assertTrue(models.Access.objects.filter(user=user, organization=org, salary=False).exists())
        self.assertTrue(models.RevenueTeamAccess.objects.filter(user=user, team=team).exists())
        self.assertTrue(models.Audit.objects.filter(user=owner, action='审核注册账号').exists())
        self.client.logout()
        response = self.client.post('/login/', dict(username='中文成员', password=self.password))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session['_auth_user_id']), user.pk)
        self.assertContains(self.client.get('/account/'), '业务权限待配置')
        self.assertRedirects(self.client.get('/'), '/account/')
        for path in ['/targets/', '/headcount/planning/', '/budgets/', '/costs/', '/analysis/',
                     '/imports/', '/imports/template/?kind=people', '/planning-upload/revenue_goals/',
                     '/planning-upload/staffing_budget/', '/costs/export/', '/people/1/']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.post(path, {}).status_code, 403)

    def test_only_superuser_can_review_even_if_staff_has_model_permission(self):
        self.signup()
        app = self.application()
        reviewer = get_user_model().objects.create_user('not-owner', password=self.password, is_staff=True)
        reviewer.user_permissions.add(Permission.objects.get(codename='change_accountapplication'))
        self.client.force_login(reviewer)
        self.assertEqual(self.review(app).status_code, 403)
        app.refresh_from_db()
        self.assertEqual(app.status, 'pending')
        self.assertFalse(app.user.is_active)

    def test_rejection_and_direct_user_activation_do_not_bypass_review(self):
        self.signup()
        app = self.application()
        self.owner()
        self.assertEqual(self.review(app, status='rejected', role='').status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.status, 'rejected')
        self.assertFalse(app.user.is_active)
        get_user_model().objects.filter(pk=app.user_id).update(is_active=True)
        self.client.logout()
        response = self.client.post('/login/', dict(username=app.user.username, password=self.password))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)
        self.client.force_login(get_user_model().objects.get(pk=app.user_id))
        self.assertRedirects(self.client.get('/account/'), '/login/')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_approval_requires_role_and_reviewed_applications_cannot_be_reapproved(self):
        self.signup()
        app = self.application()
        self.owner()
        self.assertEqual(self.review(app, role='').status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.status, 'pending')
        self.assertEqual(self.review(app).status_code, 302)
        self.assertEqual(self.review(app, role='hrbp').status_code, 403)
        self.assertEqual(self.client.get(f'/admin/workforce/accountapplication/{app.pk}/change/').status_code, 200)
        app.refresh_from_db()
        self.assertEqual(app.approved_role, 'finance')

    def test_registration_and_account_pages_do_not_expose_other_applicants(self):
        self.signup()
        app = self.application()
        self.signup(username='other-private-member')
        self.owner()
        self.review(app)
        self.client.logout()
        self.client.login(username='new-member', password=self.password)
        response = self.client.get('/account/')
        self.assertContains(response, '财务')
        self.assertNotContains(response, 'other-private-member')
        self.assertRedirects(self.client.get('/register/'), '/account/')

    def test_existing_accounts_keep_current_permissions_and_owner_sees_review_entry(self):
        self.owner()
        self.assertContains(self.client.get('/admin/'), '注册账号审核')
        self.assertEqual(self.client.get('/').status_code, 200)
        user = get_user_model().objects.create_user('legacy-account', password=self.password)
        self.client.force_login(user)
        self.assertEqual(self.client.get('/').status_code, 200)

    def test_admin_can_explicitly_enable_workspace_via_role_group(self):
        self.signup()
        app = self.application()
        self.owner()
        self.review(app)
        group = Group.objects.get(name='岗位角色 · 财务')
        group.permissions.add(Permission.objects.get(codename='access_workspace'))
        self.client.logout()
        self.client.login(username='new-member', password=self.password)
        self.assertEqual(self.client.get('/').status_code, 200)

    def test_review_form_defaults_to_requested_role(self):
        from workforce.admin import AccountReviewForm
        self.signup()
        self.assertEqual(AccountReviewForm(instance=self.application())['approved_role'].value(), 'hrbp')

    def test_staff_status_and_model_permission_do_not_bypass_workspace_gate(self):
        self.signup()
        app = self.application()
        self.owner()
        self.review(app)
        user = get_user_model().objects.get(pk=app.user_id)
        user.is_staff = True
        user.save(update_fields=['is_staff'])
        user.user_permissions.add(Permission.objects.get(codename='view_organization'))
        self.client.force_login(user)
        self.assertEqual(self.client.get('/admin/workforce/organization/').status_code, 403)


@skipUnless(connection.vendor == 'postgresql', '并发审核需要 PostgreSQL 行锁')
class RegistrationReviewConcurrencyTests(TransactionTestCase):
    def test_two_reviewers_can_only_finalize_one_decision(self):
        users = get_user_model().objects
        applicant = users.create_user('concurrent-applicant', password='Long-Review-Test-Password!', is_active=False)
        app = models.AccountApplication.objects.create(user=applicant, requested_role='hrbp')
        owners = [users.create_superuser('concurrent-owner-' + str(i), password='Long-Owner-Test-Password!')
                  for i in range(2)]
        barrier = Barrier(2)

        def review(owner_id, role):
            close_old_connections()
            try:
                browser = Client(HTTP_HOST='localhost')
                browser.force_login(users.get(pk=owner_id))
                barrier.wait(timeout=10)
                return browser.post(f'/admin/workforce/accountapplication/{app.pk}/change/',
                    dict(status='approved', approved_role=role, review_note='', _save='保存')).status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(review, owner.pk, role)
                        for owner, role in zip(owners, ['hrbp', 'finance'])]
            statuses = [attempt.result(timeout=30) for attempt in attempts]
        self.assertEqual(statuses.count(302), 1)
        self.assertTrue(all(status in {200, 302, 403} for status in statuses), statuses)
        app.refresh_from_db()
        self.assertEqual(app.status, 'approved')
        self.assertEqual(app.user.groups.count(), 1)
        self.assertEqual(models.Audit.objects.filter(action='审核注册账号').count(), 1)
