from datetime import date
from importlib import import_module
from io import StringIO

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings

from workforce import models as m


class CompanyTests(TestCase):
    def setUp(self):
        self.assertTrue(hasattr(m, 'Company'), '缺少公司工作空间模型')
        self.scope = import_module('workforce.company_scope').company_scope
        self.a = m.Company.objects.get(pk=1)
        self.b = m.Company.objects.create(name='第二家公司')
        self.admin = get_user_model().objects.create_superuser('company-admin', password='Test-company-2856!')
        m.CompanyMembership.objects.get_or_create(user=self.admin, company=self.b)
        self.client.force_login(self.admin)
        with self.scope(self.a.pk):
            self.employee_a = m.Employee.objects.create(number='E001', name='甲公司人员')
            self.month_a = m.Period.objects.create(month=date(2026, 11, 1))
            self.org_a = m.Organization.objects.create(code='HR', name='甲人力部')
        with self.scope(self.b.pk):
            self.employee_b = m.Employee.objects.create(number='E001', name='乙公司人员')
            self.month_b = m.Period.objects.create(month=date(2026, 11, 1))
            self.org_b = m.Organization.objects.create(code='HR', name='乙人力部')

    def select(self, company):
        return self.client.post('/companies/switch/', {'company': company.pk})

    def test_names_numbers_periods_are_scoped_and_context_resets(self):
        self.assertEqual(list(m.Employee.objects.values_list('name', flat=True)), ['甲公司人员'])
        with self.scope(self.b.pk):
            self.assertEqual(list(m.Employee.objects.values_list('name', flat=True)), ['乙公司人员'])
            self.assertFalse(m.Employee.objects.filter(pk=self.employee_a.pk).exists())
            self.assertEqual(m.Period.objects.get().pk, self.month_b.pk)
        self.assertEqual(m.Employee.objects.get().pk, self.employee_a.pk)

    def test_class_level_form_querysets_resolve_current_company_at_execution(self):
        class Picker(forms.Form):
            employee = forms.ModelChoiceField(queryset=m.Employee.objects.all())
        with self.scope(self.b.pk):
            form = Picker({'employee': self.employee_b.pk})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertFalse(Picker({'employee': self.employee_a.pk}).is_valid())

    def test_bulk_related_updates_keep_company_boundary(self):
        with self.scope(self.b.pk):
            assignment = m.Assignment.objects.create(employee=self.employee_b, period=self.month_b,
                organization=self.org_b, position='专员')
            other_org = m.Organization.objects.create(code='FIN', name='乙财务部')
            assignment.organization = other_org
            self.assertEqual(m.Assignment.objects.bulk_update([assignment], ['organization']), 1)
            assignment.refresh_from_db()
            self.assertEqual(assignment.organization_id, other_org.pk)
            assignment.organization = self.org_a
            with self.assertRaises(ValidationError):
                m.Assignment.objects.bulk_update([assignment], ['organization'])

    def test_cross_company_relations_and_moves_are_rejected(self):
        with self.scope(self.b.pk):
            with self.assertRaises(ValidationError):
                m.Assignment.objects.create(employee=self.employee_a, period=self.month_b,
                                            organization=self.org_b, position='专员')
            self.employee_a.company_id = self.b.pk
            with self.assertRaises(ValidationError):
                self.employee_a.save()
            with self.assertRaises(ValidationError):
                m.Employee.objects.update(company_id=self.a.pk)
            with self.assertRaises(ValidationError):
                m.Assignment.objects.bulk_create([m.Assignment(employee=self.employee_a,
                    period=self.month_b, organization=self.org_b, position='专员')])

    def test_login_selects_workspace_and_only_lists_memberships(self):
        self.client.logout()
        response = self.client.post('/login/', {'username': self.admin.username, 'password': 'Test-company-2856!'})
        self.assertRedirects(response, '/companies/', fetch_redirect_response=False)
        page = self.client.get('/companies/')
        self.assertContains(page, self.b.name)
        self.assertRedirects(self.client.get('/employees/'), '/companies/', fetch_redirect_response=False)
        self.assertEqual(self.select(self.b).status_code, 302)
        self.assertContains(self.client.get('/employees/'), '乙公司人员')
        self.assertNotContains(self.client.get('/employees/'), '甲公司人员')
        self.assertIn(self.client.get(f'/employees/{self.employee_a.pk}/').status_code, [403, 404])

    def test_membership_required_even_for_superuser(self):
        m.CompanyMembership.objects.filter(user=self.admin, company=self.b).delete()
        self.assertEqual(self.select(self.b).status_code, 403)
        self.assertNotContains(self.client.get('/companies/'), self.b.name)

    def test_old_tab_cannot_write_after_switch(self):
        self.select(self.b)
        for token in ['', str(self.a.pk)]:
            response = self.client.post(f'/employees/{self.employee_b.pk}/',
                {'name': '不能保存', '_company': token})
            self.assertEqual(response.status_code, 409)
        self.assertEqual(m.Employee.all_objects.get(pk=self.employee_b.pk).name, '乙公司人员')

    def test_create_blank_company_does_not_copy_people_or_org_structure(self):
        response = self.client.post('/companies/create/', {'name': '新公司'})
        self.assertEqual(response.status_code, 302)
        company = m.Company.objects.get(name='新公司')
        self.assertTrue(m.CompanyMembership.objects.filter(company=company, user=self.admin).exists())
        with self.scope(company.pk):
            self.assertFalse(m.Employee.objects.exists())
            self.assertFalse(m.Organization.objects.exists())
            self.assertFalse(m.Period.objects.exists())
            self.assertTrue(m.CostItem.objects.exists())

    def test_company_can_be_renamed_without_touching_data(self):
        response = self.client.post(f'/companies/{self.b.pk}/rename/', {'name': '乙公司新名称'})
        self.assertEqual(response.status_code, 302)
        self.b.refresh_from_db()
        self.assertEqual(self.b.name, '乙公司新名称')
        with self.scope(self.b.pk):
            self.assertEqual(m.Employee.objects.get().pk, self.employee_b.pk)

    @override_settings(ALLOW_SAMPLE_SEED=True, DEMO_MODE=True)
    def test_sample_company_is_added_without_changing_existing_company_or_accounts(self):
        users = get_user_model().objects.count()
        call_command('seed_simulation', new_company='模拟公司', owner=self.admin.username, stdout=StringIO())
        company = m.Company.objects.get(name='模拟公司')
        with self.scope(company.pk):
            self.assertEqual(m.Employee.objects.count(), 100)
            self.assertEqual(m.StaffingDepartment.objects.count(), 10)
        self.assertEqual(m.Employee.objects.get().name, '甲公司人员')
        self.assertEqual(get_user_model().objects.count(), users)

    def test_company_names_must_differ(self):
        response = self.client.post('/companies/create/', {'name': self.b.name})
        self.assertEqual(response.status_code, 400)

    def test_reviewers_are_members_of_current_company(self):
        from workforce.staffing_requests import reviewers_for
        with self.scope(self.b.pk):
            team = m.RevenueUnit.objects.create(name='乙团队', is_team=True)
            department = m.StaffingDepartment.objects.create(name='乙部门', team=team)
            outsider = get_user_model().objects.create_superuser('outside', password=None)
            m.CompanyMembership.objects.filter(user=outsider, company=self.b).delete()
            self.assertNotIn(outsider, reviewers_for(self.admin, department))
