from datetime import date
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from workforce import models as m
from workforce.company_scope import company_scope
from workforce.data_checks import checklist
from workforce.reports import summary


class DataCheckTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('check-owner', password=None)
        self.client.force_login(self.owner)
        self.period = m.Period.objects.create(month=date(2026, 11, 1))
        self.team = m.RevenueUnit.objects.create(name='资料检查团队', is_team=True)
        self.department = m.StaffingDepartment.objects.create(name='资料检查组', team=self.team, group='业务部')
        self.org = self.department.organization
        self.roster = m.StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=self.period.month, source='花名册', people_initialized=True)
        self.employee = m.Employee.objects.create(number='CHECK-01', name='已关联人员')
        m.StaffingMember.objects.create(roster=self.roster, employee=self.employee, name=self.employee.name)
        self.unlinked = m.StaffingMember.objects.create(roster=self.roster, name='未关联人员')
        self.approval = m.StaffingApproval.objects.create(department=self.department, period=self.period,
            headcount=3, basis='已核定')

    def page(self, **query):
        response = self.client.get('/data-checks/', {'month': '2026-11', **query})
        self.assertEqual(response.status_code, 200)
        return response

    def issues(self, **query):
        return self.page(**query).context['checklist']['issues']

    def cost(self, amount=100, **values):
        batch = m.ImportBatch.objects.create(owner=self.owner, kind='cost', filename='check.xlsx', committed=True)
        return m.CostLine.objects.create(source_system='CHECK', source_id=str(batch.pk), batch=batch,
            source_row=2, organization=self.org, period=self.period, item='福利费', kind='shared', amount=amount, **values)

    def budget(self, amount=0):
        plan = m.Plan.objects.create(organization=self.org, period=self.period, position='业务员',
            grade='L2', headcount=3, approved=True, version='V1', basis='核定依据')
        return m.Budget.objects.create(plan=plan, amount=amount, version='B1')

    def regular_user(self, role='hr'):
        user = get_user_model().objects.create_user('check-' + role)
        m.AccountApplication.objects.create(user=user, requested_role=role, approved_role=role, status='approved')
        user.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        self.client.force_login(user)
        return user

    def test_unlinked_active_members_are_counted_and_action_opens_filtered_pending_list(self):
        departed = m.StaffingMember.objects.create(roster=self.roster, name='已离职未关联', left_on=date(2026, 11, 2))
        issue, = self.issues()
        self.assertEqual((issue['code'], issue['count']), ('unlinked_employee', 1))
        self.assertEqual(issue['department_id'], self.department.pk)
        self.assertEqual(parse_qs(urlsplit(issue['url']).query),
            {'month': ['2026-11'], 'department': [str(self.department.pk)], 'view': ['pending']})
        linked = self.client.get(issue['url'])
        self.assertEqual(linked.status_code, 200)
        self.assertContains(linked, self.unlinked.name)
        self.assertNotIn(departed.name, self.page().content.decode())

    def test_fixing_employee_link_removes_issue_on_next_visit(self):
        self.assertEqual(len(self.issues()), 1)
        self.unlinked.employee = m.Employee.objects.create(number='CHECK-02', name=self.unlinked.name)
        self.unlinked.save()
        self.assertEqual(self.issues(), [])
        self.assertContains(self.page(), '当前检查范围内未发现待补项')

    def test_missing_real_approval_is_reported_but_zero_and_inherited_approval_are_valid(self):
        self.approval.is_demo = True
        self.approval.save()
        self.assertIn('missing_approval', [row['code'] for row in self.issues()])
        self.approval.is_demo = False
        self.approval.headcount = 0
        self.approval.period = m.Period.objects.create(month=date(2026, 10, 1))
        self.approval.save()
        self.assertNotIn('missing_approval', [row['code'] for row in self.issues()])

    def test_missing_roster_and_summary_only_roster_are_distinguished(self):
        self.roster.members.all().delete()
        self.roster.delete()
        self.assertEqual([row['code'] for row in self.issues()], ['missing_roster'])
        roster = m.StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=self.period.month, source='汇总', positions={'业务员': 2})
        issue, = self.issues()
        self.assertEqual(issue['code'], 'roster_details')
        self.assertEqual(issue['url'], '')
        self.assertIn('管理员', issue['action'])
        roster.people_initialized = True
        roster.positions = {}
        roster.save()
        self.assertEqual(self.issues(), [])

    def test_month_filter_does_not_use_future_roster_or_future_approval(self):
        december = m.Period.objects.create(month=date(2026, 12, 1))
        self.roster.period = december
        self.roster.save()
        self.approval.period = december
        self.approval.save()
        self.assertEqual(self.issues(), [])
        self.assertEqual([row['code'] for row in self.issues(month='2026-12')], ['unlinked_employee'])

    def test_existing_plan_or_revenue_activates_staffing_checks_within_salary_scope(self):
        for model in [m.Plan, m.Output]:
            with self.subTest(model=model.__name__):
                department = m.StaffingDepartment.objects.create(name=model.__name__ + '检查组', team=self.team)
                values = dict(organization=department.organization, period=self.period)
                if model == m.Plan:
                    values.update(position='业务员', grade='L2', headcount=2, approved=True)
                else:
                    values.update(revenue=100)
                model.objects.create(**values)
                issues = [row['code'] for row in self.issues() if row.get('department_id') == department.pk]
                self.assertEqual(issues, ['missing_approval', 'missing_roster'])
        user = self.regular_user()
        m.RevenueTeamAccess.objects.create(user=user, team=self.team)
        self.assertEqual([row['code'] for row in self.issues()], ['unlinked_employee'])

    def test_costs_require_current_month_budget_and_annual_budget_does_not_substitute(self):
        self.cost(employee=self.employee)
        batch = m.ImportBatch.objects.create(owner=self.owner, kind='budget', filename='annual.xlsx')
        m.PersonnelBudgetVersion.objects.create(department=self.department, year=2026, version='年度V1', rows=[], batch=batch)
        self.assertIn('missing_budget', [row['code'] for row in self.issues()])
        budget = self.budget(amount=0)
        self.assertNotIn('missing_budget', [row['code'] for row in self.issues()])
        budget.plan.version = 'V2'
        budget.plan.save()
        self.assertIn('missing_budget', [row['code'] for row in self.issues()])

    def test_unallocated_costs_net_reversals_within_item_but_not_across_items(self):
        self.budget()
        self.cost()
        issue = next(row for row in self.issues() if row['code'] == 'unallocated_cost')
        self.assertEqual(issue['count'], 1)
        self.assertEqual(self.client.get(issue['url']).status_code, 200)
        self.cost(amount=-100)
        self.assertNotIn('unallocated_cost', [row['code'] for row in self.issues()])
        self.cost(amount=20)
        other = self.cost(amount=-20)
        other.item = '招聘费'
        other.save()
        self.assertEqual(next(row for row in self.issues() if row['code'] == 'unallocated_cost')['count'], 2)

    def test_unplanned_active_assignment_keeps_budget_incomplete_in_both_views(self):
        self.cost(employee=self.employee)
        self.budget()
        assignment = m.Assignment.objects.create(employee=self.employee, organization=self.org,
            period=self.period, position='未核定岗位', grade='L2', in_headcount=True)
        self.assertIn('missing_budget', [row['code'] for row in self.issues()])
        self.assertFalse(summary([self.org], self.period)['budget_complete'])
        assignment.at_end = False
        assignment.save()
        self.assertNotIn('missing_budget', [row['code'] for row in self.issues()])
        self.assertTrue(summary([self.org], self.period)['budget_complete'])

    def test_budget_checks_batch_multiple_organizations(self):
        self.cost()
        self.budget()
        batch = m.ImportBatch.objects.first()
        for index in range(9):
            department = m.StaffingDepartment.objects.create(name=f'批量检查{index}', team=self.team)
            m.CostLine.objects.create(source_system='BATCH', source_id=str(index), batch=batch,
                source_row=index + 2, organization=department.organization, period=self.period,
                item='福利费', kind='shared', amount=10)
            for position in ['业务员', '主管']:
                plan = m.Plan.objects.create(organization=department.organization, period=self.period,
                    position=position, grade='L2', headcount=1, approved=True)
                m.Budget.objects.create(plan=plan, amount=0, version='B1')
        with CaptureQueriesContext(connection) as queries:
            result = checklist(self.owner, m.Organization.objects.all(), self.period)
        self.assertEqual(result['financial_org_count'], 10)
        self.assertNotIn('missing_budget', [row['code'] for row in result['issues']])
        self.assertLessEqual(len(queries), 35)

    def test_inactive_empty_departments_are_not_reported_but_historical_roster_is_checked(self):
        self.department.is_active = False
        self.department.save()
        self.assertEqual([row['code'] for row in self.issues()], ['unlinked_employee'])
        self.roster.members.all().delete()
        self.roster.delete()
        self.assertEqual(self.issues(), [])

    def test_empty_month_is_not_presented_as_complete_and_get_never_writes(self):
        before = {model.__name__: model.objects.count() for model in
            [m.Period, m.Audit, m.StaffingApproval, m.StaffingMember, m.CostLine]}
        page = self.page(month='2028-01')
        self.assertContains(page, '尚未建立该月份')
        self.assertContains(page, '/data-checks/?month=2028-01')
        self.assertNotContains(page, '当前检查范围内未发现待补项')
        self.assertEqual(before, {model.__name__: model.objects.count() for model in
            [m.Period, m.Audit, m.StaffingApproval, m.StaffingMember, m.CostLine]})
        self.assertEqual(self.client.post('/data-checks/', {'closed': '1'}).status_code, 405)
        self.period.refresh_from_db()
        self.assertFalse(self.period.closed)

    def test_closed_month_remains_read_only_and_does_not_hide_missing_data(self):
        self.period.closed = True
        self.period.save()
        response = self.page()
        self.assertContains(response, '已关账')
        self.assertEqual(len(response.context['checklist']['issues']), 1)
        self.assertEqual(self.client.get(response.context['checklist']['issues'][0]['url']).status_code, 200)

    @override_settings(SHARED_TEST_DATA=True)
    def test_shared_preview_does_not_expand_checklist_team_or_salary_scope(self):
        self.cost()
        user = self.regular_user()
        self.assertEqual(self.issues(), [])
        self.assertEqual(self.client.get('/data-checks/', {'org': self.org.pk}).status_code, 403)
        m.RevenueTeamAccess.objects.create(user=user, team=self.team)
        self.assertEqual([row['code'] for row in self.issues()], ['unlinked_employee'])
        m.Access.objects.create(user=user, organization=self.org, salary=True)
        self.assertEqual({row['code'] for row in self.issues()},
            {'unlinked_employee', 'missing_budget', 'unallocated_cost'})

    def test_finance_access_does_not_reveal_unlinked_personnel_or_inaccessible_actions(self):
        self.cost()
        user = self.regular_user('finance')
        m.Access.objects.create(user=user, organization=self.org, salary=True)
        response = self.page()
        self.assertEqual({row['code'] for row in response.context['checklist']['issues']},
            {'missing_budget', 'unallocated_cost'})
        self.assertNotContains(response, self.unlinked.name)
        for issue in response.context['checklist']['issues']:
            self.assertEqual(self.client.get(issue['url']).status_code, 200)
        m.RevenueTeamAccess.objects.create(user=user, team=self.team)
        issue = next(row for row in self.issues() if row['code'] == 'unlinked_employee')
        self.assertEqual(issue['url'], '')
        self.assertIn('HR', issue['action'])

    def test_organization_filter_rejects_out_of_scope_and_preserves_action_month(self):
        other = m.StaffingDepartment.objects.create(name='另一个检查组', team=self.team)
        m.StaffingApproval.objects.create(department=other, period=self.period, headcount=2, basis='核定')
        issues = self.issues(org=other.organization_id)
        self.assertEqual([row['code'] for row in issues], ['missing_roster'])
        self.assertEqual(parse_qs(urlsplit(issues[0]['url']).query)['department'], [str(other.pk)])
        self.assertEqual(parse_qs(urlsplit(issues[0]['url']).query)['month'], ['2026-11'])

    def test_company_switch_never_carries_issues_into_the_other_company(self):
        company = m.Company.objects.create(name='另一家检查公司')
        m.CompanyMembership.objects.create(user=self.owner, company=company)
        with company_scope(company.pk):
            m.Period.objects.create(month=date(2026, 11, 1))
        self.assertEqual(self.client.post('/companies/switch/', {'company': company.pk}).status_code, 302)
        self.assertEqual(self.issues(), [])
        self.assertNotContains(self.page(), self.department.name)
        self.assertEqual(self.client.get('/data-checks/', {'month': '2026-11', 'org': self.org.pk}).status_code, 403)

    def test_login_is_required(self):
        self.client.logout()
        self.assertEqual(self.client.get('/data-checks/').status_code, 302)
