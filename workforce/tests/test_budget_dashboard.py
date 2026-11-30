from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from workforce.planning_uploads import calculate_personnel_budget

from workforce.models import (Budget, CostLine, Period, RevenueTeamAccess, ImportBatch, PersonnelBudgetVersion,
                              StaffingDepartment, StaffingMember, StaffingRoster)


class BudgetDashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('budget-chart-admin', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.groups = []
        for index, division in enumerate(['视觉设计部', '视觉设计部', '人力资源部']):
            department = StaffingDepartment.objects.create(name=f'预算图表组{index}', group=division)
            roster = StaffingRoster.objects.create(department=department, period=self.period,
                as_of=date(2026, 11, 16), source='图表验证', first_organization=division,
                people_initialized=True)
            member = StaffingMember.objects.create(roster=roster, name=f'预算成员{index}', position='设计师')
            self.groups.append((department, member))

    def save_budgets(self):
        batch = ImportBatch.objects.create(owner=self.user, kind='personnel_budget', committed=True)
        for department, member in self.groups:
            row = calculate_personnel_budget({'业务组编号': str(department.pk), '组织名称': department.name,
                '岗位名称': member.position, '职级': 'P2', '编制数': '2', '现有在编': '1',
                '在编月实际薪酬合计': '9000', '职级薪酬中位值': '10000',
                '社保公积金费率': '0.2', '福利预算': '0', '招聘预算': '0'})
            PersonnelBudgetVersion.objects.create(department=department, year=2026, version='V1', rows=[row], batch=batch)

    def test_missing_budget_does_not_generate_estimates_from_roster(self):
        response = self.client.get('/budgets/?month=2026-11')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['budget_dashboard']['groups'], 0)
        self.assertContains(response, '当前范围暂无已保存预算')
        self.assertIsNone(self.client.get('/?month=2026-11').context['operations']['annual_budget'])

    def test_chart_and_home_share_one_saved_budget_even_with_old_source_parameter(self):
        self.save_budgets()
        for query in ['', '&source=simulation', '&source=saved']:
            response = self.client.get('/budgets/?month=2026-11' + query)
            dashboard = response.context['budget_dashboard']
            self.assertEqual(dashboard['total'], 82080000)
            self.assertEqual(dashboard['people'], 6)
            self.assertEqual(sum(sum(group['components']) for row in dashboard['divisions']
                                 for group in row['groups']), 82080000)
            row = dashboard['divisions'][0]['groups'][0]['entries'][0]
            self.assertEqual((row['existing'], row['additional'], row['actual'], row['median']), (1, 1, 900000, 1000000))
        home = self.client.get('/?month=2026-11').context['operations']
        self.assertEqual(home['annual_budget'], 820800)
        self.assertEqual(home['budget_components'], dashboard['components'])

    def test_division_filter_scopes_saved_budget_without_monthly_or_actual_costs(self):
        self.save_budgets()
        response = self.client.get('/budgets/', {'month': '2026-11', 'division': '视觉设计部'})
        dashboard = response.context['budget_dashboard']
        self.assertEqual([row['name'] for row in dashboard['divisions']], ['视觉设计部'])
        self.assertEqual(dashboard['people'], 4)
        self.assertNotContains(response, '实际成本 / 元')
        self.assertNotContains(response, '执行率')
        self.assertFalse(CostLine.objects.exists())
        self.assertFalse(Budget.objects.exists())

    def test_unknown_division_is_rejected_and_other_month_stays_empty(self):
        self.assertEqual(self.client.get('/budgets/?month=2026-11&division=不存在').status_code, 403)
        Period.objects.create(month=date(2026, 12, 1))
        response = self.client.get('/budgets/?month=2026-12')
        self.assertEqual(response.context['budget_dashboard']['divisions'], [])
        self.assertEqual(response.context['budget_dashboard']['people'], 0)

    def test_team_permissions_apply_to_charts_names_and_download(self):
        allowed = StaffingDepartment.objects.get(name='美洲业务组')
        roster = StaffingRoster.objects.create(department=allowed, period=self.period,
            as_of=date(2026, 11, 16), source='授权图表', first_organization='业务客户事业部')
        StaffingMember.objects.create(roster=roster, name='授权成员')
        viewer = get_user_model().objects.create_user('budget-chart-viewer')
        RevenueTeamAccess.objects.create(user=viewer, team=allowed.team)
        self.client.force_login(viewer)
        for suffix in ['', '&download=1']:
            response = self.client.get('/budgets/?month=2026-11' + suffix, follow=True)
            self.assertEqual(response.status_code, 200)
        response = self.client.get('/budgets/?month=2026-11&source=simulation')
        self.assertEqual(response.context['budget_dashboard']['people'], 0)
        self.assertNotContains(response, '预算成员0')
        self.assertEqual(self.client.get('/budgets/?month=2026-11&division=视觉设计部').status_code, 403)

    def test_existing_approved_budget_view_remains_available(self):
        response = self.client.get('/budgets/?month=2026-11&view=approved')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'workforce/budgets.html')

    def test_approved_scope_form_and_execution_links_keep_approved_destination(self):
        response = self.client.get('/budgets/?month=2026-11&view=approved')
        self.assertContains(response, 'name="view" value="approved"')
        response = self.client.get('/?month=2026-11')
        self.assertContains(response, 'view=approved">查看预算执行')
        response = self.client.get('/budgets/simulation/?month=2026-11', follow=True)
        self.assertContains(response, 'view=approved">批准预算记录')

    def test_changing_division_does_not_keep_an_invisible_business_group_filter(self):
        department, _ = self.groups[0]
        response = self.client.get(f'/budgets/?month=2026-11&department={department.pk}')
        self.assertNotContains(response, 'type="hidden" name="department"')
