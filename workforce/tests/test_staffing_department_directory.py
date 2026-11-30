from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce import models


class StaffingDepartmentDirectoryTests(TestCase):
    def setUp(self):
        self.Department = getattr(models, 'StaffingDepartment', None)
        self.assertIsNotNone(self.Department, '编制需要独立的完整部门目录')
        self.admin = get_user_model().objects.create_superuser('directory-owner', password=None)
        self.client.force_login(self.admin)
        self.period = models.Period.objects.create(month=date(2026, 11, 1))
        self.b = models.RevenueUnit.objects.get(name='义乌 toB', is_team=True)
        self.c = models.RevenueUnit.objects.get(name='义乌 toC', is_team=True)
        self.url = '/headcount/planning/'

    def department(self, name, team=None):
        return self.Department.objects.get(name=name, team=team or self.b)

    def url_for(self, department):
        return f'{self.url}?team={department.team_id or "shared"}&department={department.pk}&edit=1'

    def test_all_departments_can_be_selected_without_adding_revenue_targets(self):
        goals = models.RevenueGoal.objects.count()
        worksheets = models.StaffingWorksheet.objects.count()
        department = self.department('产品研发部')
        response = self.client.get(self.url_for(department))
        names = [row.name for row in response.context['staffing_departments']]
        for name in ['产品法规部', '产品研发部', '产品开发部']:
            self.assertIn(name, names)
        self.assertNotIn('美洲业务组', names)
        self.assertNotIn('TikTok渠道部', names)
        self.assertEqual(models.RevenueGoal.objects.count(), goals)
        self.assertEqual(models.StaffingWorksheet.objects.count(), worksheets)
        self.assertNotIn('人事部', list(self.b.departments.values_list('name', flat=True)))

    def test_shared_support_keeps_unconfirmed_administrative_affiliation(self):
        response = self.client.get(self.url, {'team': 'shared'})
        departments = response.context['staffing_departments']
        self.assertIn('C端人事HRBP', [row.name for row in departments])
        self.assertTrue(all(row.team_id is None for row in departments))
        self.assertFalse(models.RevenueUnit.objects.filter(is_team=True, name='共享支持').exists())

    def test_revenue_department_still_uses_its_own_authoritative_goals(self):
        department = self.department('美洲业务组')
        models.RevenueGoal.objects.create(unit=department.revenue_unit, period=self.period,
                                         value=5000000, per_capita_value=400000)
        response = self.client.get(self.url_for(department))
        row = next(row for row in response.context['staffing_dashboard']['departments']
                   if row['id'] == department.pk)
        self.assertEqual(row['suggested'], 13)
        self.assertIsNone(row['approved'])

    def test_department_added_in_goals_is_available_for_staffing(self):
        response = self.client.post('/targets/?month=2026-11', {
            'action': 'add_revenue_department', 'team': self.b.pk, 'name': '新增渠道部门',
        })
        self.assertEqual(response.status_code, 302)
        department = self.department('新增渠道部门')
        self.assertEqual(department.method, 'revenue')
        self.assertEqual(department.revenue_unit.name, '新增渠道部门')
        self.assertEqual(self.client.get(self.url_for(department)).status_code, 200)

