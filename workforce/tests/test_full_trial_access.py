from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from workforce import models as m


class FullTrialAccessTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('full-trial', is_active=True)
        self.company = m.Company.objects.create(name='试用模拟公司')
        self.application = m.AccountApplication.objects.create(user=self.user,
            requested_role='recruitment', approved_role='recruitment', status='approved')

    def test_disabled_mode_keeps_existing_permissions(self):
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff or self.user.is_superuser)
        self.assertFalse(m.CompanyMembership.objects.filter(user=self.user, company=self.company).exists())

    @override_settings(FULL_TRIAL_ACCESS=True)
    def test_command_enables_existing_approved_user_for_all_companies_and_is_idempotent(self):
        call_command('configure_full_trial_access', verbosity=0)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff and self.user.is_superuser)
        self.assertTrue(m.CompanyMembership.objects.filter(user=self.user, company=self.company).exists())
        self.assertEqual(self.application.approved_role, 'recruitment')
        count = m.Audit.all_objects.filter(action='开通全功能试用').count()
        call_command('configure_full_trial_access', verbosity=0)
        self.assertEqual(m.Audit.all_objects.filter(action='开通全功能试用').count(), count)
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/companies/'), self.company.name)
        self.assertEqual(self.client.post('/companies/switch/', {'company': self.company.pk}).status_code, 302)
        self.assertEqual(self.client.get('/employees/').status_code, 200)
        self.assertEqual(self.client.get('/admin/').status_code, 200)

    @override_settings(FULL_TRIAL_ACCESS=True)
    def test_new_approval_and_new_company_are_automatically_included(self):
        user = get_user_model().objects.create_user('next-trial', is_active=False)
        application = m.AccountApplication.objects.create(user=user, requested_role='finance')
        user.is_active = True
        user.save(update_fields=['is_active'])
        application.status, application.approved_role = 'approved', 'finance'
        application.save()
        user.refresh_from_db()
        self.assertTrue(user.is_staff and user.is_superuser)
        self.assertTrue(m.CompanyMembership.objects.filter(user=user, company=self.company).exists())
        company = m.Company.objects.create(name='后建试用公司')
        self.assertTrue(m.CompanyMembership.objects.filter(user=user, company=company).exists())

    @override_settings(FULL_TRIAL_ACCESS=True)
    def test_pending_rejected_and_disabled_accounts_are_not_enabled(self):
        for index, (status, active) in enumerate([('pending', True), ('rejected', True), ('approved', False)]):
            user = get_user_model().objects.create_user(f'excluded-{index}', is_active=active)
            m.AccountApplication.objects.create(user=user, requested_role='hrbp',
                approved_role='hrbp' if status == 'approved' else '', status=status)
            user.refresh_from_db()
            self.assertFalse(user.is_staff or user.is_superuser)
            self.assertFalse(m.CompanyMembership.objects.filter(user=user, company=self.company).exists())

    @override_settings(FULL_TRIAL_ACCESS=True)
    def test_approved_trial_admin_can_create_company_without_duplicate_membership(self):
        call_command('configure_full_trial_access', verbosity=0)
        self.user.refresh_from_db()
        self.client.force_login(self.user)
        response = self.client.post('/companies/create/', {'name': '试用用户新建公司'})
        self.assertEqual(response.status_code, 302)
        company = m.Company.objects.get(name='试用用户新建公司')
        self.assertEqual(m.CompanyMembership.objects.filter(user=self.user, company=company).count(), 1)

    @override_settings(FULL_TRIAL_ACCESS=True)
    def test_reactivated_approved_user_is_automatically_enabled(self):
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.user.is_active = True
        self.user.save(update_fields=['is_active'])
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_staff and self.user.is_superuser)
        self.assertTrue(m.CompanyMembership.objects.filter(user=self.user, company=self.company).exists())

    @override_settings(FULL_TRIAL_ACCESS=True)
    def test_revoke_restores_original_flags_and_preserves_original_memberships(self):
        original = set(m.CompanyMembership.objects.filter(user=self.user).values_list('pk', flat=True))
        call_command('configure_full_trial_access', verbosity=0)
        call_command('configure_full_trial_access', revoke=True, verbosity=0)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_staff or self.user.is_superuser)
        self.assertEqual(set(m.CompanyMembership.objects.filter(user=self.user).values_list('pk', flat=True)), original)
