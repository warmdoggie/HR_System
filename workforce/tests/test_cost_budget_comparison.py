from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce import models as m
from workforce.company_scope import company_scope


class CostBudgetComparisonTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('expense-budget', password='test')
        self.company = m.Company.objects.create(name='费用预算测试公司')
        m.CompanyMembership.objects.get_or_create(company=self.company, user=self.user)
        self.enterContext(company_scope(self.company.pk))
        self.client.force_login(self.user)
        session = self.client.session
        session['company_id'] = self.company.pk
        session.save()
        self.period = m.Period.objects.create(month=date(2026, 3, 1))
        self.january = m.Period.objects.create(month=date(2026, 1, 1))
        self.team = m.RevenueUnit.objects.create(name='测试团队', is_team=True)
        self.department = m.StaffingDepartment.objects.create(name='交付组', team=self.team)
        self.org = self.department.organization
        self.batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
        self.budget('V1', '120000')
        self.budget('V2', '150000')

    def budget(self, version, total, department=None):
        return m.PersonnelBudgetVersion.objects.create(department=department or self.department,
            year=2026, version=version, rows=[{'年度合计': total}], batch=self.batch)

    def cost(self, amount, **changes):
        return m.CostLine.objects.create(**(dict(organization=self.org, period=self.period,
            batch=self.batch, source_system='TEST', source_id=str(m.CostLine.objects.count()),
            source_row=1, item='基本工资', kind='direct', amount=amount) | changes))

    def comparison(self, **query):
        response = self.client.get('/costs/', {'month': '2026-03', **query})
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context.get('budget_comparison'), '缺少年度预算与月度实际对比')
        return response.context['budget_comparison']

    def test_monthly_costs_include_corrections_and_compare_ytd_with_annual_budget(self):
        self.cost('10000', period=self.january)
        self.cost('18000')
        self.cost('2000', item='招聘费', kind='shared')
        self.cost('-1000', item='招聘费', kind='shared')
        future = m.Period.objects.create(month=date(2026, 4, 1))
        previous = m.Period.objects.create(month=date(2025, 12, 1))
        self.cost('999999', period=future)
        self.cost('999999', period=previous)
        state = self.comparison()
        self.assertEqual(state['annual_budget'], Decimal('150000'))
        self.assertEqual(state['actual'], Decimal('29000'))
        self.assertEqual(state['remaining'], Decimal('121000'))
        self.assertEqual([r['actual'] for r in state['months']], [10000, None, 19000])
        self.assertEqual(state['months'][-1]['cumulative'], Decimal('29000'))
        self.assertEqual(state['missing_months'], 1)
        self.assertEqual(m.CostLine.objects.count(), 6)

    def test_version_selection_changes_budget_only_and_filters_do_not_shrink_comparison(self):
        self.cost('30000')
        old = self.comparison(budget_version='V1', q='no-matching-person', item='不存在')
        self.assertEqual((old['annual_budget'], old['actual'], old['remaining'], old['rate']),
            (120000, 30000, 90000, 25))
        new = self.comparison(budget_version='V2', view='details')
        self.assertEqual((new['annual_budget'], new['actual'], new['rate']), (150000, 30000, 20))
        invalid = self.comparison(budget_version='不存在')
        self.assertIsNone(invalid['annual_budget'])
        self.assertIsNone(invalid['remaining'])

    def test_missing_actual_is_not_zero_and_explicit_zero_is_recorded(self):
        empty = self.comparison()
        self.assertIsNone(empty['actual'])
        self.assertIsNone(empty['remaining'])
        self.assertEqual(empty['missing_months'], 3)
        self.cost('0')
        zero = self.comparison()
        self.assertEqual((zero['actual'], zero['remaining'], zero['rate']), (0, 150000, 0))
        self.assertEqual(zero['months'][-1]['missing_organizations'], 0)

    def test_missing_budget_cannot_compare_partial_budget_with_all_actuals(self):
        other = m.StaffingDepartment.objects.create(name='未填预算组', team=self.team)
        self.cost('10000')
        self.cost('5000', organization=other.organization)
        state = self.comparison()
        self.assertEqual(state['actual'], 15000)
        self.assertIsNone(state['annual_budget'])
        self.assertIsNone(state['remaining'])
        self.assertEqual(state['missing_budgets'], [other.organization.name])
        self.assertEqual(self.comparison(org=self.org.pk)['remaining'], 140000)

    def test_zero_budget_and_overspend_do_not_hide_negative_balance(self):
        self.budget('零预算', '0')
        self.cost('160000')
        zero = self.comparison(budget_version='零预算')
        self.assertEqual(zero['remaining'], -160000)
        self.assertIsNone(zero['rate'])
        state = self.comparison(budget_version='V1')
        self.assertEqual(state['remaining'], -40000)
        self.assertGreater(state['rate'], 100)

    def test_chart_months_keep_missing_zero_and_negative_corrections_distinct(self):
        self.cost('10000', period=self.january)
        self.cost('-500')
        response = self.client.get('/costs/', {'month': '2026-03'})
        charts = response.context['cost_charts']
        self.assertEqual([row['actual'] for row in charts['months']], [10000, None, -500])
        self.assertEqual([row['cumulative'] for row in charts['months']], [10000, None, 9500])
        self.assertEqual(charts['months'][-1]['month'], '2026-03')
        february = m.Period.objects.create(month=date(2026, 2, 1))
        self.cost('0', period=february)
        charts = self.client.get('/costs/', {'month': '2026-03'}).context['cost_charts']
        self.assertEqual(charts['months'][1]['actual'], 0)
        self.assertEqual(charts['months'][1]['cumulative'], 10000)

    def test_chart_items_match_selected_month_and_scope_without_ledger_filters(self):
        other = m.StaffingDepartment.objects.create(name='另一组', team=self.team)
        self.cost('10000')
        self.cost('1000', item='福利费', kind='shared')
        self.cost('-200', item='招聘费', kind='shared')
        self.cost('999999', period=self.january)
        self.cost('999999', organization=other.organization)
        response = self.client.get('/costs/', {'month': '2026-03', 'org': self.org.pk,
            'q': '不匹配的人员', 'item': '不存在', 'budget_version': 'V1'})
        charts = response.context['cost_charts']
        self.assertEqual(charts['items'], [dict(item='基本工资', amount=10000),
            dict(item='福利费', amount=1000), dict(item='招聘费', amount=-200)])
        self.assertEqual(response.context['budget_comparison']['annual_budget'], 120000)
        self.assertEqual(response.context['budget_comparison']['actual'], 1010799)

    def test_expense_charts_and_monthly_costs_follow_both_ledger_views(self):
        self.cost('137600')
        for view in ('summary', 'details'):
            with self.subTest(view=view):
                response = self.client.get('/costs/', {'month': '2026-03', 'view': view})
                self.assertContains(response, 'id="cost-trend-chart"', count=1)
                self.assertContains(response, 'id="cost-items-chart"', count=1)
                self.assertNotContains(response, '查看科目金额')
                content = response.content.decode(response.charset)
                trend = content.index('id="cost-trend-chart"')
                monthly_costs = content.index('逐月实际费用 ·')
                self.assertGreater(trend, content.index('id="cost-records"'))
                self.assertLess(trend, monthly_costs)
                self.assertLess(monthly_costs, content.index('id="cost-items-chart"'))

    def test_costs_page_keeps_expense_trend_without_the_annual_comparison_chart(self):
        self.cost('30000')

        response = self.client.get('/costs/', {'month': '2026-03', 'budget_version': 'V1'})

        self.assertContains(response, 'id="cost-trend-chart"')
        self.assertContains(response, 'id="cost-budget-version"')
        self.assertContains(response, 'action="/costs/#cost-budget"')
        self.assertContains(response, '2 个月费用未录齐')
        self.assertNotContains(response, '请核对实际科目与预算范围')
        self.assertNotContains(response, 'id="cost-annual-chart"')
        self.assertNotContains(response, '按已录费用剩余')
        self.assertNotContains(response, '已录费用占年度预算')
        self.assertNotIn('annual_budget', response.context['cost_charts'])

    def test_salary_and_company_scope_protect_all_months_and_budget_versions(self):
        another = m.Company.objects.create(name='其他公司')
        with company_scope(another.pk):
            period = m.Period.objects.create(month=date(2026, 3, 1))
            department = m.StaffingDepartment.objects.create(name='其他公司部门')
            batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
            m.CostLine.objects.create(organization=department.organization, period=period,
                batch=batch, source_system='PRIVATE', source_id='1', source_row=1,
                item='基本工资', kind='direct', amount=999999)
            m.PersonnelBudgetVersion.objects.create(department=department, year=2026,
                version='其他公司版本', rows=[{'年度合计': '999999'}], batch=batch)
        private = m.StaffingDepartment.objects.create(name='不可见组', team=self.team)
        self.budget('私有版本', '999999', private)
        self.cost('999999', organization=private.organization)
        self.cost('1000')
        reader = get_user_model().objects.create_user('expense-reader')
        m.CompanyMembership.objects.get_or_create(company=self.company, user=reader)
        m.Access.objects.create(user=reader, organization=self.org, salary=True)
        m.RevenueTeamAccess.objects.create(user=reader, team=self.team)
        self.client.force_login(reader)
        session = self.client.session
        session['company_id'] = self.company.pk
        session.save()
        state = self.comparison()
        self.assertEqual((state['annual_budget'], state['actual']), (150000, 1000))
        self.assertNotIn('私有版本', state['versions'])
        self.assertNotIn('其他公司版本', state['versions'])
        for view in ['', 'details']:
            response = self.client.get('/costs/', {'month': '2026-03', 'view': view})
            charts = response.context['cost_charts']
            self.assertEqual(charts['items'], [dict(item='基本工资', amount=1000)])
            self.assertEqual(response.context['budget_comparison']['actual'], 1000)
        self.assertEqual(self.client.get('/costs/', {'org': private.organization_id}).status_code, 403)
        m.Access.objects.filter(user=reader).update(salary=False)
        self.assertEqual(self.client.get('/costs/').status_code, 403)

