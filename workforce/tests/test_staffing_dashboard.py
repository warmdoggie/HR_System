from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import (
    Access, Assignment, Employee, Organization, Period, Plan, RevenueGoal,
    RevenueUnit, StaffingApproval, StaffingDepartment, StaffingRevision, StaffingWorksheet,
)


class StaffingDashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('dashboard-owner', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.unit = self.department.revenue_unit
        self.goal = RevenueGoal.objects.create(unit=self.unit, period=self.period,
                                               value=3000000, per_capita_value=300000)
        self.url = f'/headcount/planning/?team={self.department.team_id}&department={self.department.pk}&month=2026-11'

    def row(self, response):
        self.assertTrue(any('staffing_dashboard' in context for context in response.context),
                        '编制预算页面需要提供看板数据')
        return next(row for row in response.context['staffing_dashboard']['departments']
                    if row['id'] == self.department.pk)

    def test_planning_opens_chart_dashboard_without_people(self):
        before = StaffingWorksheet.objects.count()
        response = self.client.get(self.url)
        self.assertTemplateUsed(response, 'workforce/staffing_dashboard.html')
        self.assertContains(response, '岗位编制')
        self.assertNotContains(response, '岗位在岗人员')
        self.assertNotContains(response, 'hc-roster')
        self.assertEqual(StaffingWorksheet.objects.count(), before)
        self.assertEqual((self.row(response)['approved'], self.row(response)['actual']), (None, 7))
        self.assertEqual(self.row(response)['suggested'], 10)
        self.assertEqual(self.row(response)['jobs'], [dict(name='销售专员', approved=None, actual=7)])

    def test_live_target_changes_dashboard_without_rewriting_saved_worksheet(self):
        self.goal.value = 3300000
        self.goal.save()
        response = self.client.get(self.url)
        self.assertIsNone(self.row(response)['approved'])
        self.assertEqual(self.row(response)['suggested'], 11)
        self.assertEqual(StaffingWorksheet.objects.get(key='sales-b').inputs['approved'], 9)

    def test_missing_goal_is_unknown_but_zero_goal_is_zero(self):
        self.goal.value = None
        self.goal.save()
        self.assertIsNone(self.row(self.client.get(self.url))['suggested'])
        self.assertIsNone(self.row(self.client.get(self.url))['approved'])
        self.goal.value = 0
        self.goal.save()
        self.assertEqual(self.row(self.client.get(self.url))['suggested'], 0)
        self.assertIsNone(self.row(self.client.get(self.url))['approved'])

    def test_other_month_does_not_reuse_current_month_headcount(self):
        worksheet = StaffingWorksheet.objects.get(department=self.department)
        worksheet.target_period = self.period
        worksheet.save()
        Period.objects.create(month=date(2026, 10, 1))
        response = self.client.get(self.url.replace('2026-11', '2026-10'))
        self.assertEqual(response.context['staffing_dashboard']['month'], '2026-10')
        row = self.row(response)
        self.assertIsNone(row['actual'])
        self.assertIsNone(row['approved'])
        self.assertEqual(row['jobs'], [])

    def test_linked_authorized_monthly_positions_supply_counts_without_names(self):
        organization = Organization.objects.create(code='dashboard-sales', name='销售组织')
        self.unit.organization = organization
        self.unit.save()
        Plan.objects.create(organization=organization, period=self.period, position='销售',
                            grade='P1', headcount=3, approved=True, basis='批准记录')
        for name, position, at_end in [('保密姓名甲', '销售', True), ('保密姓名乙', '销售支持', True),
                                       ('离岗姓名', '销售', False)]:
            employee = Employee.objects.create(number=name, name=name)
            Assignment.objects.create(employee=employee, organization=organization, period=self.period,
                                      position=position, grade='P1', at_end=at_end)
        response = self.client.get(self.url)
        row = self.row(response)
        self.assertEqual(row['actual'], 2)
        self.assertEqual(row['jobs'], [dict(name='销售', approved=3, actual=1),
                                      dict(name='销售支持', approved=None, actual=1)])
        self.assertNotContains(response, '保密姓名甲')
        self.assertNotContains(response, '保密姓名乙')

    def test_unscoped_organization_positions_are_not_exposed(self):
        organization = Organization.objects.create(code='dashboard-private', name='未授权组织')
        self.unit.organization = organization
        self.unit.save()
        Plan.objects.create(organization=organization, period=self.period, position='不可见岗位',
                            grade='P1', headcount=99, approved=True, basis='批准记录')
        viewer = get_user_model().objects.create_user('dashboard-viewer')
        allowed = Organization.objects.create(code='dashboard-allowed', name='已授权组织')
        Access.objects.create(user=viewer, organization=allowed)
        self.client.force_login(viewer)
        response = self.client.get(self.url)
        self.assertNotContains(response, '不可见岗位')
        self.assertNotIn('不可见岗位', str(self.row(response)['jobs']))

    def test_unknown_attendance_only_hides_the_affected_positions_count(self):
        organization = Organization.objects.create(code='dashboard-incomplete', name='待核对组织')
        self.unit.organization = organization
        self.unit.save()
        for number, position, at_end in [('known', '销售', True), ('unknown', '销售支持', None)]:
            employee = Employee.objects.create(number=number, name=number)
            Assignment.objects.create(employee=employee, organization=organization, period=self.period,
                                      position=position, grade='P1', at_end=at_end)
        row = self.row(self.client.get(self.url))
        self.assertIsNone(row['actual'])
        self.assertEqual(row['jobs'], [dict(name='销售', approved=None, actual=1),
                                      dict(name='销售支持', approved=None, actual=None)])

    def test_dashboard_has_no_measurement_settings_entry(self):
        response = self.client.get(self.url)
        self.assertNotContains(response, '测算设置')
        self.assertContains(response, '提交招聘材料')
        self.assertContains(response, '编制调整申请')

    def test_old_editor_parameters_keep_dashboard_available(self):
        for parameters in ['&edit=1', '&case=sales-b']:
            with self.subTest(parameters=parameters):
                response = self.client.get(self.url + parameters)
                self.assertTemplateUsed(response, 'workforce/staffing_dashboard.html')
                self.assertNotContains(response, '填写测算依据')
                self.assertEqual(self.row(response)['suggested'], 10)

    def test_retired_simulation_url_is_unavailable(self):
        for method in [self.client.get, self.client.post]:
            with self.subTest(method=method.__name__):
                response = method('/headcount/simulation/?case=sales-b')
                self.assertEqual(response.status_code, 404)

    def test_old_editor_cannot_write_worksheets_or_approvals(self):
        before = list(StaffingWorksheet.objects.order_by('pk').values())
        approvals = list(StaffingApproval.objects.order_by('pk').values())
        revisions = StaffingRevision.objects.count()
        for parameters in ['&edit=1', '&case=sales-b']:
            with self.subTest(parameters=parameters):
                response = self.client.post(self.url + parameters,
                    dict(action='save', version='0', approved='99', approval_basis='旧页面提交'))
                self.assertEqual(response.status_code, 405)
        self.assertEqual(list(StaffingWorksheet.objects.order_by('pk').values()), before)
        self.assertEqual(list(StaffingApproval.objects.order_by('pk').values()), approvals)
        self.assertEqual(StaffingRevision.objects.count(), revisions)

    def test_headcount_entry_opens_dashboard(self):
        response = self.client.get('/headcount/?month=2026-11', follow=True)
        self.assertEqual(response.redirect_chain, [('/headcount/planning/?month=2026-11&org=', 302)])
        self.assertTemplateUsed(response, 'workforce/staffing_dashboard.html')


class StaffingTargetIntegrationTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('target-link-owner', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.products = [StaffingDepartment.objects.get(name=name) for name in
                         ['产品法规部', '产品研发部', '产品开发部']]

    def rows(self, month='2026-11'):
        response = self.client.get('/headcount/planning/', dict(month=month, division='产品项目事业部'))
        self.assertEqual(response.status_code, 200)
        return {row['id']:row for row in response.context['staffing_dashboard']['departments']}

    def save_goal(self, department, value, per_capita):
        response = self.client.post('/targets/?month=2026-11', dict(action='save_revenue_department',
            unit=department.revenue_unit_id, **{f'value_{department.revenue_unit_id}':value,
                                               f'per_capita_{department.revenue_unit_id}':per_capita}))
        self.assertEqual(response.status_code, 302)

    def test_saved_product_targets_immediately_drive_staffing_despite_legacy_ratio_method(self):
        worksheets = list(StaffingWorksheet.objects.order_by('pk').values())
        StaffingApproval.objects.create(department=self.products[0],period=self.period,headcount=2,basis='人工核定')
        for department, value, per_capita in zip(self.products,['1111','11112','11122'],['32','22','12']):
            self.assertEqual(department.method,'ratio')
            self.save_goal(department,value,per_capita)
        rows = self.rows()
        self.assertEqual([rows[department.pk]['suggested'] for department in self.products],[35,506,927])
        self.assertEqual(rows[self.products[0].pk]['approved'],2)
        self.assertIsNone(rows[self.products[1].pk]['approved'])
        self.assertEqual(list(StaffingWorksheet.objects.order_by('pk').values()),worksheets)

    def test_goal_changes_zero_and_missing_values_are_read_live_in_the_matching_month(self):
        department=self.products[0]
        self.save_goal(department,'1111','32')
        self.assertEqual(self.rows()[department.pk]['suggested'],35)
        goal=RevenueGoal.objects.get(unit=department.revenue_unit,period=self.period)
        goal.per_capita_value=100
        goal.save()
        self.assertEqual(self.rows()[department.pk]['suggested'],12)
        goal.value=0
        goal.save()
        self.assertEqual(self.rows()[department.pk]['suggested'],0)
        for missing in [None,0]:
            goal.per_capita_value=missing
            goal.save()
            self.assertIsNone(self.rows()[department.pk]['suggested'])
        Period.objects.create(month=date(2026,12,1))
        self.assertIsNone(self.rows('2026-12')[department.pk]['suggested'])

    def test_linked_identity_drives_calculation_when_display_names_differ(self):
        department=self.products[0]
        unit=department.revenue_unit
        unit.name='同部门的旧显示名称'
        unit.save()
        self.save_goal(department,'100','30')
        row=self.rows()[department.pk]
        self.assertEqual(row['name'],'产品法规部')
        self.assertEqual(row['suggested'],4)
        self.assertEqual(StaffingDepartment.objects.filter(revenue_unit=unit).count(),1)

    def test_missing_linked_goal_never_falls_back_to_saved_ratio_parameters(self):
        department=self.products[0]
        StaffingWorksheet.objects.create(key='product-legacy-parameters',department=department,team=department.team,
            method='ratio',start_date=date(2026,11,1),end_date=date(2026,11,30),basis='旧比例参数',
            inputs=dict(department=department.name,position='专员',business_people=100,support_ratio=10,
                        approved=8,on_job=5))
        self.assertIsNone(self.rows()[department.pk]['suggested'])
