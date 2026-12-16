import io
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from openpyxl import Workbook
from openpyxl import load_workbook

from workforce import models as m, planning_uploads as uploads, importing
from workforce.services import organizations, preview_import, commit_import
from workforce.staffing_people import sync_positions


class OperatingSyncTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('operating-admin', password=None)
        self.client.force_login(self.user)
        self.period = m.Period.objects.create(month=date(2026, 11, 1))
        self.org = m.Organization.objects.create(code='OPERATING', name='经营测试组')
        self.team = m.RevenueUnit.objects.create(name='经营测试团队', is_team=True)
        self.unit = m.RevenueUnit.objects.create(name='经营测试目标', parent=self.team, organization=self.org)
        self.department = m.StaffingDepartment.objects.create(name='经营测试组', group='测试事业部',
            team=self.team, revenue_unit=self.unit)
        self.roster = m.StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=date(2026, 11, 1), source='测试导入', people_initialized=True)
        for name in ['甲', '乙']:
            m.StaffingMember.objects.create(roster=self.roster, name=name, position='设计师')
        sync_positions(self.roster)
        self.approval = m.StaffingApproval.objects.create(department=self.department,
            period=self.period, headcount=3, basis='核定文件')

    def overview(self, **query):
        response = self.client.get('/', {'month': '2026-11', **query})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context.get('operations'), '主页尚未读取新版业务数据')
        return response

    def test_roster_and_approval_replace_old_counts_and_follow_live_changes(self):
        employee = m.Employee.objects.create(number='OLD', name='旧快照')
        m.Assignment.objects.create(employee=employee, organization=self.org, period=self.period,
            position='旧岗位', grade='L1', at_start=True, at_end=True)
        m.Plan.objects.create(organization=self.org, period=self.period, position='旧岗位', grade='L1',
            headcount=9, approved=True)
        state = self.overview().context['operations']['staffing']
        self.assertEqual((state['people'], state['approved'], state['available'], state['over']), (2, 3, 1, 0))
        self.approval.headcount = 1
        self.approval.save()
        self.assertEqual(self.overview().context['operations']['staffing']['over'], 1)
        self.roster.members.filter(name='乙').update(left_on=date(2026, 11, 20))
        sync_positions(self.roster)
        state = self.overview().context['operations']['staffing']
        self.assertEqual((state['people'], state['over']), (1, 0))

    def test_missing_approval_is_pending_instead_of_all_people_overstaffed(self):
        self.approval.delete()
        state = self.overview().context['operations']['staffing']
        self.assertIsNone(state['approved'])
        self.assertEqual(state['over'], 0)
        self.assertEqual(state['missing_approvals'], 1)
        self.assertIsNone(state['available'])

    def test_month_filter_does_not_copy_roster_or_costs_from_previous_month(self):
        december = m.Period.objects.create(month=date(2026, 12, 1))
        response = self.overview(month=str(december))
        state = response.context['operations']['staffing']
        self.assertIsNone(state['people'])
        self.assertEqual(state['approved'], 3)
        self.assertContains(response, 'name="month"')
        self.assertContains(response, '待导入')

    def test_team_and_department_targets_are_displayed_without_double_counting(self):
        m.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000000)
        m.RevenueGoal.objects.create(unit=self.unit, period=self.period, value=400000, per_capita_value=200000)
        state = self.overview().context['operations']
        self.assertEqual(next(row for row in state['targets'] if row['team'] == self.team)['value'], Decimal('1000000'))
        self.assertEqual(state['rows'][0]['target'], Decimal('400000'))
        self.assertIsNone(state['rows'][0]['revenue'])
        self.assertIsNone(state['rows'][0]['annual_budget'])

    def test_home_budget_components_match_budget_module_and_total(self):
        home = self.overview().context['operations']
        budget = self.client.get('/budgets/?month=2026-11').context['budget_dashboard']
        self.assertEqual(home['budget_components'], budget['components'])
        self.assertEqual(sum(home['budget_components']), 0)
        self.assertIsNone(home['annual_budget'])

    def test_target_progress_follows_income_and_preserves_missing_and_zero(self):
        goal = m.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000)
        def target():
            return next(t for t in self.overview().context['operations']['targets'] if t['team'] == self.team)
        self.assertIsNone(target()['percent'])
        output = m.Output.objects.create(organization=self.org, period=self.period, business='渠道', revenue=0)
        self.assertEqual(target()['percent'], 0)
        output.revenue = 1200
        output.save()
        self.assertEqual(target()['percent'], 120)
        self.assertEqual(target()['width'], 100)
        goal.start_date, goal.end_date = date(2026, 10, 1), date(2026, 12, 31)
        goal.save()
        self.assertIsNone(target()['percent'])
        self.assertEqual(target()['note'], '目标期限与本月不同')

    def test_annual_target_uses_complete_months_up_to_selected_month(self):
        previous = m.Period.objects.create(month=date(2026, 10, 1))
        future = m.Period.objects.create(month=date(2026, 12, 1))
        for period, value in [(previous, 368), (self.period, 416), (future, 600)]:
            m.Output.objects.create(organization=self.org, period=period, business='渠道', revenue=value)
        for period in [previous, self.period]:
            m.RevenueGoal.objects.create(unit=self.team, period=period, value=4800,
                start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))

        october = self.overview(month='2026-10')
        november = self.overview()
        target = next(row for row in november.context['operations']['targets'] if row['team'] == self.team)
        self.assertEqual(target['actual'], 416)
        self.assertEqual(target['annual_actual'], 784)
        self.assertEqual(target['monthly_reference'], 400)
        self.assertEqual(target['percent'].quantize(Decimal('.1')), Decimal('16.3'))
        self.assertContains(october, '7.67%')
        self.assertContains(november, '16.33%')
        self.assertContains(self.overview(view='details'), '收入齐全 2 / 11 个月')

        other = m.Organization.objects.create(code='SECOND-OPERATING', name='第二测试组')
        m.StaffingDepartment.objects.create(name=other.name, team=self.team, organization=other)
        m.Output.objects.create(organization=other, period=self.period, business='渠道', revenue=84)
        target = next(row for row in self.overview().context['operations']['targets'] if row['team'] == self.team)
        self.assertEqual(target['annual_actual'], 500)
        self.assertEqual(target['covered_months'], 1)

    def test_missing_team_group_prevents_partial_income_completion_rate(self):
        m.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000)
        m.Output.objects.create(organization=self.org, period=self.period, business='渠道', revenue=1200)
        m.StaffingDepartment.objects.create(name='未录入收入组', team=self.team)
        target = next(t for t in self.overview().context['operations']['targets'] if t['team'] == self.team)
        self.assertIsNone(target['percent'])

    def test_hiring_overview_matches_module_and_tracks_pending_application(self):
        application = m.StaffingRequest.objects.create(department=self.department, period=self.period,
            kind='recruitment', position='设计师', count=1, reason='补缺', created_by=self.user, status='ready')
        home = self.overview().context['operations']['hiring']
        module = self.client.get('/hiring/?month=2026-11').context
        stats = self.client.get('/hiring/?view=stats&year=2026&span=11').context['totals']
        self.assertEqual(home['arrivals'], stats['arrivals'])
        self.assertEqual(home['arrival'], module['hiring_charts']['arrival'])
        self.assertEqual(home['ready'], 1)
        application.status = 'cancelled'
        application.save()
        self.assertEqual(self.overview().context['operations']['hiring']['ready'], 0)

    def budget_file(self, salary):
        book = Workbook()
        book.remove(book.active)
        for kind, title, values in [
            ('staffing_inputs', '编制测算参数', {}),
            ('staffing_approved', '核定编制', {'核定编制数': 4, '依据': '导入核定'}),
            ('personnel_budget', '人员预算', {'岗位名称': '设计师', '职级': 'L2', '编制数': 4,
                '现有在编': 2, '在编月实际薪酬合计': salary * 2, '职级薪酬中位值': salary, '社保公积金费率': 0, '福利预算': 0, '招聘预算': 0}),
        ]:
            sheet = book.create_sheet(title)
            headers = ['团队', '部门/事业部', '业务组'] + [key for key in uploads.HEADERS[kind]
                if key not in ['业务组编号', '组织名称']] + ['业务组编号']
            sheet.append(headers)
            if not values:
                continue
            values.update({'团队': self.team.name, '部门/事业部': self.department.group,
                '业务组': self.department.name, '业务组编号': str(self.department.pk)})
            sheet.append([values.get(key, '') for key in headers])
        output = io.BytesIO()
        book.save(output)
        return SimpleUploadedFile('编制与预算.xlsx', output.getvalue())

    def test_confirmed_import_and_latest_budget_version_sync_without_becoming_monthly_cost(self):
        batch = uploads.preview(self.user, self.budget_file(10000), 'staffing_budget', self.period, 'V1')
        self.assertFalse(batch.errors)
        self.assertIsNone(self.overview().context['operations']['annual_budget'])
        uploads.commit(self.user, batch.pk)
        state = self.overview().context['operations']
        self.assertEqual(state['staffing']['approved'], 4)
        self.assertEqual(state['annual_budget'], Decimal('480000'))
        self.assertIsNone(state['rows'][0]['cost'])
        self.assertIsNone(state['rows'][0]['budget'])
        batch = uploads.preview(self.user, self.budget_file(12000), 'staffing_budget', self.period, 'V2')
        self.assertFalse(batch.errors)
        uploads.commit(self.user, batch.pk)
        self.assertEqual(self.overview().context['operations']['annual_budget'], Decimal('576000'))
        dashboard = self.client.get('/budgets/?month=2026-11').context['budget_dashboard']
        self.assertEqual(dashboard['total'], 57600000)
        self.assertEqual(self.overview().context['operations']['budget_components'], dashboard['components'])

    def test_cost_and_output_follow_explicit_organization_link_and_recorded_zero_is_present(self):
        state = self.overview().context['operations']
        self.assertIsNone(state['rows'][0]['cost'])
        batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
        line = m.CostLine.objects.create(organization=self.org, period=self.period, batch=batch,
            source_system='TEST', source_id='1', source_row=2, item='工资', kind='direct', amount=0)
        m.Output.objects.create(organization=self.org, period=self.period, business='销售', revenue=60000)
        row = self.overview().context['operations']['rows'][0]
        self.assertEqual((row['cost'], row['revenue']), (0, 60000))
        self.assertEqual(self.overview().context['finance_insights']['cost_rate'], 0)
        line.amount = 9000
        line.save()
        self.assertEqual(self.overview().context['operations']['rows'][0]['cost'], 9000)
        self.assertEqual(self.overview().context['finance_insights']['cost_rate'], 15)

    def test_incomplete_cost_scope_has_no_company_cost_rate(self):
        batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
        m.CostLine.objects.create(organization=self.org, period=self.period, batch=batch,
            source_system='TEST', source_id='partial', source_row=2, item='工资', kind='direct', amount=9000)
        m.Output.objects.create(organization=self.org, period=self.period, business='销售', revenue=60000)
        department = m.StaffingDepartment.objects.create(name='成本待补组', team=self.team)
        m.StaffingRoster.objects.create(department=department, period=self.period,
            as_of=self.period.month, positions={'业务员': 1})
        m.Output.objects.create(organization=department.organization, period=self.period, business='渠道', revenue=1000)
        self.assertIsNone(self.overview().context['finance_insights']['cost_rate'])

    def test_financial_chart_is_hidden_until_records_exist_and_zero_has_no_bar(self):
        empty = self.overview(view='details')
        self.assertFalse(empty.context['has_financial_trend'])
        self.assertIsNotNone(empty.context.get('financial_chart'))
        self.assertIsNone(empty.context['financial_chart'][-1]['cost'])
        batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
        m.CostLine.objects.create(organization=self.org, period=self.period, batch=batch,
            source_system='TEST', source_id='zero', source_row=2, item='工资', kind='direct', amount=0)
        response = self.overview(view='details')
        self.assertTrue(response.context['has_financial_trend'])
        self.assertEqual(response.context['financial_chart'][-1]['cost'], 0)
        self.assertIsNone(response.context['financial_chart'][-1]['budget'])

    def test_team_scope_and_organization_filter_do_not_expose_other_departments(self):
        outsider = m.RevenueUnit.objects.create(name='不可见团队', is_team=True)
        private_department = m.StaffingDepartment.objects.create(team=outsider, name='不可见组', group='不可见部门')
        private_roster = m.StaffingRoster.objects.create(department=private_department,
            period=self.period, as_of=self.period.month, people_initialized=True)
        m.StaffingMember.objects.create(roster=private_roster, name='不可见成员')
        user = get_user_model().objects.create_user('operating-member')
        m.RevenueTeamAccess.objects.create(user=user, team=self.team)
        m.Access.objects.create(user=user, organization=self.org, salary=True)
        self.client.force_login(user)
        response = self.overview(view='details')
        self.assertEqual([row['department'].pk for row in response.context['operations']['rows']], [self.department.pk])
        self.assertNotContains(response, '不可见组')
        self.assertNotContains(response, '不可见成员')
        self.assertEqual(len(response.context['organization_visuals']['members']), 2)
        self.assertEqual(len(self.overview(org=self.org.pk).context['operations']['rows']), 1)

    def test_analysis_organization_view_uses_same_operating_rows(self):
        response = self.client.get('/analysis/?month=2026-11')
        self.assertIsNotNone(response.context.get('operations'))
        self.assertEqual(response.context['operations']['staffing']['people'], 2)

    def test_business_group_gets_stable_cost_organization_and_preserves_existing_link(self):
        self.assertEqual(getattr(self.department, 'organization_id', None), self.org.pk)
        department = m.StaffingDepartment.objects.create(name='新业务组', team=self.team)
        self.assertIsNotNone(department.organization_id)
        organization = department.organization
        self.assertEqual(organization.code, f'BG-{department.pk}')
        department.name = '改名业务组'
        department.save()
        department.refresh_from_db()
        self.assertEqual(department.organization_id, organization.pk)
        self.assertEqual(department.organization.name, '改名业务组')

    def test_team_scope_includes_new_organizations_without_granting_salary_permission(self):
        user = get_user_model().objects.create_user('team-only')
        m.RevenueTeamAccess.objects.create(user=user, team=self.team)
        self.assertIn(self.org, organizations(user))
        self.assertFalse(organizations(user, salary=True).exists())

    def test_linked_roster_is_accepted_by_both_cost_imports_without_duplicate_personnel_snapshot(self):
        employee = m.Employee.objects.create(number='SYNC-1', name='甲')
        self.roster.members.filter(name='甲').update(employee=employee)
        row = dict(source_system='SYNC', source_id='001', month='2026-11', org_code=self.org.code,
            employee_no=employee.number, item='基本工资', amount='9000', kind='direct', note='')
        preview = preview_import(self.user, [row])
        self.assertFalse(preview['errors'])
        commit_import(self.user, preview['batch_id'])
        self.assertFalse(m.Assignment.objects.filter(employee=employee).exists())
        self.assertEqual(self.overview().context['operations']['rows'][0]['cost'], 9000)
        detail = self.client.get(f'/people/{employee.pk}/?month=2026-11')
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, '9,000.00')
        self.assertEqual(m.Audit.objects.filter(action='查看人员成本').count(), 1)
        item = m.CostItem.objects.filter(name='基本工资').first()
        native = {'期间': '2026-11', '组织编码': self.org.code, '工号': employee.number, '姓名': employee.name,
            '科目编码': item.code, '科目名称': item.name, '金额': '10000', '数据来源': '工资表',
            '是否分摊': '否', '批次号': '工资V2', '备注': '更正', '_row': 2}
        _, errors, _, _, _ = importing.validate_native(self.user, [native], 'cost', {})
        self.assertFalse(errors)
        other = m.Organization.objects.create(code='WRONG', name='其他组')
        row['org_code'] = other.code
        self.assertTrue(preview_import(self.user, [row])['errors'])

    def test_cost_template_contains_current_business_group_codes(self):
        response = self.client.get('/imports/template/?kind=cost&month=2026-11')
        book = load_workbook(io.BytesIO(response.content))
        self.assertIn('组织目录', book.sheetnames)
        rows = list(book['组织目录'].values)
        self.assertIn((self.org.code, self.org.name, self.team.name, self.department.group, self.department.name), rows)

    def test_legacy_financial_amounts_do_not_mix_with_business_group_headlines(self):
        legacy = m.Organization.objects.create(code='DEMO-OLD', name='旧演示组织')
        batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
        m.CostLine.objects.create(organization=legacy, period=self.period, batch=batch,
            source_system='DEMO', source_id='OLD', source_row=2, item='工资', kind='direct', amount=341000)
        m.Output.objects.create(organization=legacy, period=self.period, business='演示', revenue=3000000)
        m.Output.objects.create(organization=self.org, period=self.period, business='本组', revenue=10000)
        response = self.overview()
        self.assertFalse(response.context['summary']['has_costs'])
        self.assertEqual(response.context['summary']['revenue'], 10000)
        self.assertFalse(self.overview(view='details').context['trend'][-1]['has_costs'])
        self.assertEqual(self.overview(org=legacy.pk).context['summary']['cost'], 341000)

    def test_team_goal_visible_before_department_data_has_been_imported(self):
        self.approval.delete()
        self.roster.members.all().delete()
        self.roster.delete()
        m.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1500000)
        response = self.overview()
        target = next(row for row in response.context['operations']['targets'] if row['team'] == self.team)
        self.assertEqual(target['value'], 1500000)

    def test_business_group_scope_survives_navigation_to_staffing_and_budget(self):
        query = {'month': '2026-11', 'org': self.org.pk}
        staffing = self.client.get('/headcount/planning/', query)
        self.assertEqual(staffing.context['staffing_dashboard']['selected'], self.department.pk)
        budget = self.client.get('/budgets/', query)
        self.assertEqual([row['id'] for row in budget.context['budget_departments']], [self.department.pk])

    def test_established_accounting_link_cannot_be_rebound_to_another_target(self):
        other = m.RevenueUnit.objects.create(name='另一目标', parent=self.team)
        self.department.revenue_unit = other
        with self.assertRaises(ValidationError):
            self.department.full_clean()
        unlinked = m.StaffingDepartment.objects.create(name='无目标业务组', team=self.team)
        unlinked.revenue_unit = self.unit
        with self.assertRaises(ValidationError):
            unlinked.clean()


@override_settings(DEMO_MODE=True)
class DemoDirectoryTests(TestCase):
    def test_empty_business_directory_still_allows_demo_initialization(self):
        call_command('seed_demo', stdout=io.StringIO())
        self.assertEqual(m.CostLine.objects.count(), 101)
