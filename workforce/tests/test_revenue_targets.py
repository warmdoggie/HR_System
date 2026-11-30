from datetime import date
from decimal import Decimal
from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase

from workforce import models


class RevenueTargetsTests(TestCase):
    def setUp(self):
        self.assertTrue(hasattr(models, 'RevenueUnit'), '缺少大团队与小部门的营收目标结构')
        self.assertTrue(hasattr(models, 'RevenueGoal'), '缺少分别保存的两级营收目标')
        self.user = get_user_model().objects.create_superuser('owner', password='test-password')
        self.period = models.Period.objects.create(month=date(2026, 11, 1))
        self.team = models.RevenueUnit.objects.get(name='杭州', is_team=True)
        self.self_dept = self.team.departments.get(name='自营')
        self.bd = self.team.departments.get(name='BD')
        self.client.force_login(self.user)

    def goal(self, unit, value):
        return models.RevenueGoal.objects.create(unit=unit, period=self.period, value=value)

    def test_overall_and_department_targets_are_not_added_together(self):
        self.goal(self.team, 1000)
        self.goal(self.self_dept, 600)
        self.goal(self.bd, 300)
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        row = next(r for r in response.context['revenue_teams'] if r['unit'] == self.team)
        self.assertEqual(row['value'], Decimal('1000'))
        self.assertEqual(row['allocated'], Decimal('900'))
        self.assertEqual(row['gap'], Decimal('100'))
        self.assertContains(response, '义乌 toB')
        self.assertContains(response, '义乌 toC')
        self.assertContains(response, '杭州')

    def test_team_form_saves_two_levels_and_keeps_blank_distinct_from_zero(self):
        result = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue', 'team': self.team.pk,
            'unit_ids': f'{self.team.pk},{self.self_dept.pk},{self.bd.pk}',
            f'value_{self.team.pk}': '1000.25', f'value_{self.self_dept.pk}': '0',
            f'value_{self.bd.pk}': '',
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.team).value, Decimal('1000.25'))
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.self_dept).value, 0)
        self.assertIsNone(models.RevenueGoal.objects.get(unit=self.bd).value)
        self.assertEqual(models.Audit.objects.filter(action='保存营收目标').count(), 1)

    def test_invalid_department_amount_does_not_partially_save_the_team(self):
        response = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue', 'team': self.team.pk,
            'unit_ids': f'{self.team.pk},{self.self_dept.pk},{self.bd.pk}',
            f'value_{self.team.pk}': '1000', f'value_{self.self_dept.pk}': '-1',
            f'value_{self.bd.pk}': '300',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '自营')
        self.assertFalse(models.RevenueGoal.objects.exists())

    def test_closed_month_does_not_save_revenue_targets(self):
        self.period.closed = True
        self.period.save()
        result = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue', 'team': self.team.pk,
        })
        self.assertContains(result, '已关账')
        self.assertFalse(models.RevenueGoal.objects.exists())

    def test_new_department_creates_linked_cost_organization(self):
        count = models.Organization.objects.count()
        result = self.client.post('/targets/?month=2026-11', {
            'action': 'add_revenue_department', 'team': self.team.pk, 'name': '杭州渠道运营',
        })
        self.assertEqual(result.status_code, 302)
        self.assertTrue(self.team.departments.filter(name='杭州渠道运营').exists())
        self.assertEqual(models.Organization.objects.count(), count + 1)
        unit = self.team.departments.get(name='杭州渠道运营')
        self.assertEqual(unit.organization_id, unit.staffing_department.organization_id)

    def test_legacy_targets_are_preserved_and_can_be_assigned_without_changing_amount(self):
        org = models.Organization.objects.create(code='OLD', name='原有部门')
        old = models.Target.objects.create(organization=org, period=self.period, metric='revenue', value=1234, basis='原有依据')
        migration = import_module('workforce.migrations.0009_seed_revenue_units')
        migration.seed_revenue_units(apps, None)
        unit = models.RevenueUnit.objects.get(organization=org)
        self.assertIsNone(unit.parent)
        self.assertEqual(models.RevenueGoal.objects.get(unit=unit).value, 1234)
        result = self.client.post('/targets/?month=2026-11', {
            'action': 'assign_revenue_department', 'unit': unit.pk, 'team': self.team.pk,
        })
        self.assertEqual(result.status_code, 302)
        unit.refresh_from_db(); old.refresh_from_db()
        self.assertEqual(unit.parent, self.team)
        self.assertEqual(old.value, 1234)
        self.assertEqual(models.RevenueGoal.objects.get(unit=unit).value, 1234)

    def test_other_team_goals_are_read_only_without_edit_permission(self):
        org = models.Organization.objects.create(code='SELF', name='自营组织')
        self.self_dept.organization = org
        self.self_dept.save()
        self.goal(self.team, Decimal('9876543.21'))
        self.goal(self.bd, Decimal('654321.98'))
        user = get_user_model().objects.create_user('hrbp', password='test-password')
        models.Access.objects.create(user=user, organization=org)
        self.client.force_login(user)
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        self.assertContains(response, '9,876,543.21')
        self.assertNotContains(response, 'name="value_')
        self.assertNotContains(response, 'revenue-child-details')
        denied = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue', 'team': self.team.pk,
        })
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.team).value, Decimal('9876543.21'))

    def test_changed_department_list_requires_refresh_before_bulk_save(self):
        response = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue', 'team': self.team.pk,
            'unit_ids': str(self.team.pk), f'value_{self.team.pk}': '1000',
        })
        self.assertContains(response, '刷新')
        self.assertFalse(models.RevenueGoal.objects.exists())

    def test_get_does_not_create_targets_and_hierarchy_cannot_have_a_third_level(self):
        count = models.RevenueGoal.objects.count()
        self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        self.assertEqual(models.RevenueGoal.objects.count(), count)
        invalid = models.RevenueUnit(name='三级部门', parent=self.self_dept)
        with self.assertRaises(ValidationError):
            invalid.full_clean()

    def test_department_user_can_save_own_goal_without_changing_other_goals(self):
        org = models.Organization.objects.create(code='OWN', name='自营组织')
        self.self_dept.organization = org
        self.self_dept.save()
        self.goal(self.team, 1000)
        self.goal(self.bd, 300)
        user = get_user_model().objects.create_user('department-user')
        models.Access.objects.create(user=user, organization=org)
        models.RevenueTeamAccess.objects.create(user=user, team=self.team)
        self.client.force_login(user)
        result = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue_department', 'unit': self.self_dept.pk,
            f'value_{self.self_dept.pk}': '500',
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.self_dept).value, 500)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.team).value, 1000)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.bd).value, 300)
        other = models.RevenueUnit.objects.create(name='其他团队部门', parent=models.RevenueUnit.objects.get(name='义乌 toB', is_team=True))
        denied = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue_department', 'unit': other.pk,
            f'value_{other.pk}': '1',
        })
        self.assertEqual(denied.status_code, 403)

    def test_invalid_record_id_is_rejected_without_saving(self):
        response = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue', 'team': 'invalid',
        })
        self.assertEqual(response.status_code, 400)
        self.assertFalse(models.RevenueGoal.objects.exists())

    def test_team_form_saves_with_csrf_protection_enabled(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get('/targets/?month=2026-11')
        result = client.post('/targets/?month=2026-11', {
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
            'action': 'save_revenue', 'team': self.team.pk,
            'unit_ids': f'{self.team.pk},{self.self_dept.pk},{self.bd.pk}',
            f'value_{self.team.pk}': '1000', f'value_{self.self_dept.pk}': '600',
            f'value_{self.bd.pk}': '400',
        })
        self.assertEqual(result.status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.team).value, 1000)

    def dated_payload(self, start='2026-11-05', end='2026-12-15'):
        return {'action': 'save_revenue', 'team': self.team.pk,
                'unit_ids': f'{self.team.pk},{self.self_dept.pk},{self.bd.pk}',
                f'value_{self.team.pk}': '1000', f'value_{self.self_dept.pk}': '600',
                f'value_{self.bd.pk}': '400', 'start_date': start, 'end_date': end}

    def test_target_date_range_is_saved_for_team_and_departments(self):
        result = self.client.post('/targets/?month=2026-11', self.dated_payload())
        self.assertEqual(result.status_code, 302)
        for goal in models.RevenueGoal.objects.all():
            self.assertEqual(goal.start_date, date(2026, 11, 5))
            self.assertEqual(goal.end_date, date(2026, 12, 15))
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        self.assertContains(response, 'value="2026-11-05"')
        self.assertContains(response, 'value="2026-12-15"')

    def test_invalid_or_missing_date_does_not_save_amounts(self):
        for start, end in [('2026-11-30', '2026-11-01'), ('', '2026-11-30'), ('bad', '2026-11-30')]:
            with self.subTest(start=start, end=end):
                result = self.client.post('/targets/?month=2026-11', self.dated_payload(start, end))
                self.assertEqual(result.status_code, 200)
                self.assertFalse(models.RevenueGoal.objects.exists())

    def test_month_boundaries_are_default_dates(self):
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        self.assertContains(response, 'type="date"')
        self.assertContains(response, 'value="2026-11-01"')
        self.assertContains(response, 'value="2026-11-30"')

    def test_department_save_inherits_team_dates(self):
        self.client.post('/targets/?month=2026-11', self.dated_payload())
        result = self.client.post('/targets/?month=2026-11', {
            'action': 'save_revenue_department', 'unit': self.self_dept.pk,
            f'value_{self.self_dept.pk}': '700',
        })
        self.assertEqual(result.status_code, 302)
        goal = models.RevenueGoal.objects.get(unit=self.self_dept)
        self.assertEqual(goal.start_date, date(2026, 11, 5))
        self.assertEqual(goal.end_date, date(2026, 12, 15))

    def test_different_date_ranges_are_not_summed(self):
        self.client.post('/targets/?month=2026-11', self.dated_payload())
        models.RevenueGoal.objects.filter(unit=self.bd).update(start_date=date(2026, 11, 1))
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        row = next(r for r in response.context['revenue_teams'] if r['unit'] == self.team)
        self.assertEqual(row['allocated'], 600)
        self.assertEqual(row['different_dates'], 1)
        self.assertNotContains(response, 'revenue-child-details')

    def test_legacy_department_entry_inherits_existing_team_range(self):
        org = models.Organization.objects.create(code='LEGACY', name='自营组织')
        self.self_dept.organization = org
        self.self_dept.save()
        models.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000,
            start_date=date(2026, 11, 5), end_date=date(2026, 12, 15))
        result = self.client.post('/targets/?month=2026-11', {
            'organization': org.pk, 'metric': 'revenue', 'value': '600', 'basis': '原有表单',
        })
        self.assertEqual(result.status_code, 302)
        goal = models.RevenueGoal.objects.get(unit=self.self_dept)
        self.assertEqual(goal.start_date, date(2026, 11, 5))
        self.assertEqual(goal.end_date, date(2026, 12, 15))
