from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from workforce import models as m
from workforce.company_scope import company_scope


class AnalysisPeriodTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('time-analysis', password=None)
        self.company = m.Company.objects.create(name='周期分析测试公司')
        m.CompanyMembership.objects.get_or_create(company=self.company, user=self.user)
        self.enterContext(company_scope(self.company.pk))
        self.client.force_login(self.user)
        session = self.client.session
        session['company_id'] = self.company.pk
        session.save()
        self.org = m.Organization.objects.create(code='SALES', name='销售部')
        self.batch = m.ImportBatch.objects.create(owner=self.user, committed=True)
        self.url = reverse('analysis')

    def record_month(self, month, cost, revenue, org=None):
        period, _ = m.Period.objects.get_or_create(month=date.fromisoformat(f'{month}-01'))
        organization = org or self.org
        if cost is not None:
            m.CostLine.objects.create(source_system='TEST', source_id=f'{organization.code}-{month}',
                period=period, organization=organization, amount=cost, batch=self.batch,
                source_row=1, kind='direct', item='基本工资')
        if revenue is not None:
            m.Output.objects.create(period=period, organization=organization, business='渠道', revenue=revenue)
        return period

    def record_people(self, period, count, *, org=None, at_end=True):
        org = org or self.org
        for number in range(count):
            employee, _ = m.Employee.objects.get_or_create(number=f'{org.code}-{number}', defaults={'name': '员工'})
            m.Assignment.objects.create(period=period, organization=org, employee=employee,
                position='销售', grade='P1', at_start=True, at_end=at_end)

    def rows(self, window):
        return [(str(row['period']), row['cost'], row['revenue']) for row in window['rows']]

    def test_single_month_reads_existing_ledger_for_selected_organization(self):
        self.record_month('2026-09', 999, 999)
        self.record_month('2026-10', 120, 500)
        self.record_month('2025-10', 90, 450)
        other = m.Organization.objects.create(code='OPS', name='运营部')
        self.record_month('2026-10', 1000, 2000, org=other)

        response = self.client.get(self.url, {'dimension': 'time', 'month': '2026-10', 'org': self.org.pk})

        self.assertContains(response, '实际营收')
        current, prior = response.context['time_windows']
        self.assertEqual(self.rows(current), [('2026-10', 120, 500)])
        self.assertEqual(self.rows(prior), [('2025-10', 90, 450)])
        self.assertContains(response, f'/costs/?month=2026-10&amp;org={self.org.pk}')


    def test_monthly_reconciliation_shows_both_per_person_metrics_in_the_same_row(self):
        period = self.record_month('2026-10', 120, 500)
        self.record_people(period, 2)

        response = self.client.get(self.url, {'dimension': 'time', 'month': str(period), 'org': self.org.pk})

        self.assertContains(response, '月度批准预算 / 元')
        self.assertContains(response, '人均营收 / 元')
        self.assertContains(response, '<td class="num">250.00</td>', html=True)
        self.assertContains(response, '<td class="num">60.00</td>', html=True)
    def test_quarter_uses_calendar_boundaries_in_both_years(self):
        for year in (2025, 2026):
            for month in (6, 7, 8, 9, 10):
                self.record_month(f'{year}-{month:02}', month, month * 10)

        response = self.client.get(self.url, {'dimension': 'time', 'mode': 'quarter', 'month': '2026-08'})

        self.assertContains(response, '去年同期')
        current, prior = response.context['time_windows']
        self.assertEqual(self.rows(current), [('2026-09', 9, 90), ('2026-08', 8, 80), ('2026-07', 7, 70)])
        self.assertEqual(self.rows(prior), [('2025-09', 9, 90), ('2025-08', 8, 80), ('2025-07', 7, 70)])

    def test_custom_range_shifts_both_endpoints_and_supports_missing_months(self):
        for month in ('2024-10', '2024-11', '2025-01', '2025-02', '2025-10', '2025-12', '2026-01', '2026-02'):
            self.record_month(month, 20, 50)

        response = self.client.get(self.url, {'dimension': 'time', 'mode': 'custom',
            'start_month': '2025-11', 'end_month': '2026-01'})

        self.assertContains(response, '2025-11 至 2026-01')
        self.assertContains(response, '2024-11 至 2025-01')
        current, prior = response.context['time_windows']
        self.assertEqual(self.rows(current), [('2026-01', 20, 50), ('2025-12', 20, 50)])
        self.assertEqual(self.rows(prior), [('2025-01', 20, 50), ('2024-11', 20, 50)])

    def test_reversed_range_shows_error_without_loading_monthly_records(self):
        self.record_month('2026-06', 40, 160)

        response = self.client.get(self.url, {'dimension': 'time', 'mode': 'custom',
            'start_month': '2026-07', 'end_month': '2026-06'})

        self.assertContains(response, '结束月份不能早于开始月份')
        self.assertNotContains(response, '去年同期')

    def test_quarter_can_be_selected_even_if_reference_month_is_unestablished(self):
        self.record_month('2026-07', 0, 0)
        self.record_month('2025-07', 15, 35)

        response = self.client.get(self.url, {'dimension': 'time', 'mode': 'quarter', 'month': '2026-08'})

        self.assertContains(response, '2026-07 至 2026-09')
        current, prior = response.context['time_windows']
        self.assertEqual(self.rows(current), [('2026-07', 0, 0)])
        self.assertEqual(self.rows(prior), [('2025-07', 15, 35)])

    def test_costs_month_selector_queries_the_new_month_for_the_same_department(self):
        self.record_month('2026-10', 120, 500)
        self.record_month('2026-11', 200, 600)

        response = self.client.get(reverse('costs'), {'mode': 'month', 'month': '2026-11', 'org': self.org.pk})

        self.assertContains(response, '周期经营汇总 · 2026-11')
        self.assertContains(response, 'name="mode"')
        self.assertEqual(response.context['summary']['cost'], 200)
        self.assertContains(response, '年度预算执行')
        self.assertContains(response, '去年同期 2025-11 暂无数据')
        self.assertContains(response, '<details class="cost-period-details">')
        self.assertNotContains(response, 'class="metric-strip"')
        self.assertNotContains(response, '所选周期内尚未建立经营月份')

    def test_costs_quarter_shows_both_periods_with_monthly_drilldown(self):
        for month in ('2025-10', '2025-11', '2026-09', '2026-10', '2026-11'):
            self.record_month(month, 120, 500)

        response = self.client.get(reverse('costs'), {'mode': 'quarter', 'month': '2026-11', 'org': self.org.pk})

        self.assertContains(response, '本期 · 2026-10 至 2026-12')
        self.assertContains(response, '去年同期 · 2025-10 至 2025-12')
        current, prior = response.context['time_windows']
        self.assertEqual(self.rows(current), [('2026-11', 120, 500), ('2026-10', 120, 500)])
        self.assertEqual(self.rows(prior), [('2025-11', 120, 500), ('2025-10', 120, 500)])
        self.assertContains(response, f'/costs/?month=2026-10&amp;org={self.org.pk}')
        self.assertNotContains(response, '上传修改')
        self.assertNotContains(response, '年度预算执行')

    def test_costs_custom_range_uses_only_selected_months(self):
        for month in ('2025-12', '2026-01', '2026-02'):
            self.record_month(month, 100, 300)

        response = self.client.get(reverse('costs'), {'mode': 'custom', 'start_month': '2025-12', 'end_month': '2026-01'})

        self.assertContains(response, '2025-12 至 2026-01')
        current, prior = response.context['time_windows']
        self.assertEqual(self.rows(current), [('2026-01', 100, 300), ('2025-12', 100, 300)])
        self.assertEqual(self.rows(prior), [])

    def test_costs_monthly_summary_matches_ledger_in_selected_department(self):
        period = self.record_month('2026-11', 200, 600)
        self.record_people(period, 1, at_end=False)
        other = m.Organization.objects.create(code='OPS', name='运营部')
        self.record_month('2026-11', 900, 900, org=other)

        response = self.client.get(reverse('costs'), {'month': '2026-11', 'org': self.org.pk})

        self.assertContains(response, '周期经营汇总')
        self.assertContains(response, '1,200.00')
        self.assertContains(response, 'id="cost-period-chart"')
        chart_row, = response.context['department_chart']
        self.assertEqual(chart_row, dict(label='销售部', revenue=600, cost=200, per_capita=1200, per_cost=400))
        self.assertNotContains(response, '<th scope="col">数据说明</th>')
        department, = response.context['period_departments']
        self.assertEqual(department['organization'], self.org)
        self.assertEqual((department['revenue'], department['cost'], department['per_capita'], department['per_cost']),
            (600, 200, 1200, 400))
        self.assertEqual(response.context['summary']['cost'], department['cost'])

    def test_costs_quarter_divides_period_amounts_by_average_monthly_staff_per_department(self):
        other = m.Organization.objects.create(code='OPS', name='运营部')
        for month, people, cost, revenue in ((7, 10, 20000, 100000), (8, 12, 30000, 120000), (9, 14, 40000, 140000)):
            period = self.record_month(f'2026-{month:02}', cost, revenue)
            self.record_people(period, people)
            self.record_month(f'2026-{month:02}', 50, 120, org=other)
            self.record_people(period, 2, org=other)
            prior = self.record_month(f'2025-{month:02}', 20000, 90000)
            self.record_people(prior, 10)

        response = self.client.get(reverse('costs'), {'mode': 'quarter', 'month': '2026-08'})

        self.assertContains(response, '30,000.00')
        self.assertContains(response, '7,500.00')
        rows = {row['organization'].pk: row for row in response.context['period_departments']}
        self.assertEqual(set(rows), {self.org.pk, other.pk})
        self.assertEqual((rows[self.org.pk]['revenue'], rows[self.org.pk]['cost'],
            rows[self.org.pk]['per_capita'], rows[self.org.pk]['per_cost']), (360000, 90000, 30000, 7500))
        self.assertEqual((rows[other.pk]['per_capita'], rows[other.pk]['per_cost']), (180, 75))
        comparison = rows[self.org.pk]['comparison']
        self.assertEqual(comparison['cost'], dict(current=90000, previous=60000, change=30000, rate=50))
        self.assertEqual(comparison['per_cost'], dict(current=7500, previous=6000, change=1500, rate=25))
        self.assertIsNone(rows[other.pk]['comparison']['cost']['rate'])

    def test_costs_monthly_yoy_compares_both_period_totals_and_per_person_values(self):
        self.record_people(self.record_month('2026-11', 300, 800), 4)
        self.record_people(self.record_month('2025-11', 250, 600), 5)

        response = self.client.get(reverse('costs'), {'month': '2026-11', 'org': self.org.pk})

        self.assertContains(response, 'data-cost-yoy')
        self.assertContains(response, '同比 +66.67%')
        row, = response.context['period_departments']
        self.assertEqual(row['comparison']['cost'], dict(current=300, previous=250, change=50, rate=20))
        self.assertEqual(row['comparison']['per_cost'], dict(current=75, previous=50, change=25, rate=50))

    def test_date_range_queries_occurrence_dates_and_same_dates_last_year(self):
        category = m.CostCategory.objects.create(code='1', name='工资', direct=True)
        item = m.CostItem.objects.create(code='1-01', name='基本工资', category=category)
        for year, people, revenue, cost in ((2025, 2, 1000, 300), (2026, 4, 2400, 500)):
            period = self.record_month(f'{year}-11', None, None)
            self.record_people(period, people)
            for day in (9, 10, 20, 21):
                occurred_on = date(year, 11, day)
                m.Output.objects.create(organization=self.org, period=period, business='按日渠道',
                    occurred_on=occurred_on, revenue=revenue if day == 10 else 0 if day == 20 else 9000)
                m.CostLine.objects.create(organization=self.org, period=period, amount=cost if day in (10, 20) else 8000,
                    occurred_on=occurred_on, batch=self.batch, source_system='TEST',
                    source_id=f'{year}-{day}', source_row=day, kind='direct', item=item.name)
            expense_period = self.record_month(f'{year}-12', None, None)
            expense = m.Expense.objects.create(organization=self.org, period=expense_period, occurred_on=date(year, 11, 20),
                reference=f'SUP-{year}', cost_item=item, amount=100, created_by=self.user)
            for index, amount in enumerate((100, -100, 100), 1):
                m.CostLine.objects.create(organization=self.org, period=expense_period, expense=expense, amount=amount,
                    batch=self.batch, source_system='TEST', source_id=f'{year}-extra-{index}', source_row=index,
                    kind='direct', item=item.name)

        response = self.client.get(reverse('costs'), {'mode': 'dates',
            'start_date': '2026-11-10', 'end_date': '2026-11-20', 'org': self.org.pk})

        self.assertContains(response, '2026-11-10 至 2026-11-20')
        self.assertContains(response, '2025-11-10 至 2025-11-20')
        self.assertContains(response, 'data-cost-yoy')
        row, = response.context['period_departments']
        self.assertEqual(row['comparison']['revenue'], dict(current=2400, previous=1000, change=1400, rate=140))
        self.assertEqual(row['comparison']['per_cost']['change'], -75)
        self.assertEqual(row['comparison']['per_cost']['rate'].quantize(Decimal('.01')), Decimal('-21.43'))

    def test_date_range_excludes_month_only_values_from_partial_month_but_includes_a_whole_month(self):
        period = self.record_month('2026-11', 400, 800)
        self.record_people(period, 4)
        m.Output.objects.create(organization=self.org, period=period, business='按日渠道',
            occurred_on=date(2026, 11, 20), revenue=200)
        prior = self.record_month('2025-11', None, None)
        m.Output.objects.create(organization=self.org, period=prior, business='按日渠道',
            occurred_on=date(2025, 11, 20), revenue=100)
        response = self.client.get(reverse('costs'), {'mode': 'dates',
            'start_date': '2026-11-10', 'end_date': '2026-11-20'})
        self.assertContains(response, '仅有月度金额')
        row, = response.context['period_departments']
        self.assertEqual(row['revenue'], 200)
        self.assertIsNone(row['cost'])
        self.assertEqual(row['comparison']['revenue'], dict(current=200, previous=100, change=None, rate=None))

        whole = self.client.get(reverse('costs'), {'mode': 'dates',
            'start_date': '2026-11-01', 'end_date': '2026-11-30'})
        row, = whole.context['period_departments']
        self.assertEqual((row['cost'], row['revenue']), (400, 1000))

    def test_date_range_validates_order_and_maps_leap_day_to_prior_february_end(self):
        invalid = self.client.get(reverse('costs'), {'mode': 'dates',
            'start_date': '2024-02-29', 'end_date': '2024-02-28'})
        self.assertContains(invalid, '结束日期不能早于开始日期')
        prior = self.record_month('2023-02', None, None)
        m.Output.objects.create(organization=self.org, period=prior, business='按日渠道',
            occurred_on=date(2023, 2, 28), revenue=200)
        response = self.client.get(reverse('costs'), {'mode': 'dates',
            'start_date': '2024-02-29', 'end_date': '2024-02-29'})
        self.assertContains(response, '去年同期 2023-02-28')
        row, = response.context['period_departments']
        self.assertEqual(row['comparison']['revenue']['previous'], 200)

    def test_cross_month_date_range_weights_monthly_headcount_by_days(self):
        for month, people, day in (('2026-10', 3, date(2026, 10, 31)), ('2026-11', 7, date(2026, 11, 3))):
            period = self.record_month(month, None, None)
            self.record_people(period, people)
            m.Output.objects.create(organization=self.org, period=period, business='按日渠道',
                occurred_on=day, revenue=120)
        response = self.client.get(reverse('costs'), {'mode': 'dates',
            'start_date': '2026-10-31', 'end_date': '2026-11-03'})
        row, = response.context['period_departments']
        self.assertEqual((row['average'], row['revenue'], row['per_capita']), (6, 240, 40))

    def test_actual_revenue_admin_accepts_daily_values_and_prevents_overlaps(self):
        period = self.record_month('2026-11', None, None)
        url = reverse('admin:workforce_output_add')
        payload = dict(organization=self.org.pk, period=period.pk, business='渠道', revenue='300', _company=self.company.pk)
        for day in ('2026-11-10', '2026-11-11'):
            self.assertEqual(self.client.post(url, dict(payload, occurred_on=day)).status_code, 302)
        self.assertContains(self.client.post(url, dict(payload, occurred_on='2026-12-01')), '营收日期必须在归属月份内')
        self.assertContains(self.client.post(url, payload), '请按月或按日择一录入')
        self.assertEqual(m.Output.objects.count(), 2)
        response = self.client.get(reverse('costs'), {'month': '2026-11'})
        self.assertEqual(response.context['period_departments'][0]['revenue'], 600)

    def test_costs_yoy_keeps_difference_if_prior_basis_is_zero_or_negative(self):
        self.record_people(self.record_month('2026-11', 300, 800), 4)
        self.record_people(self.record_month('2025-11', -20, 0), 4)

        response = self.client.get(reverse('costs'), {'month': '2026-11', 'org': self.org.pk})

        row, = response.context['period_departments']
        self.assertEqual(row['comparison']['revenue'], dict(current=800, previous=0, change=800, rate=None))
        self.assertEqual(row['comparison']['cost'], dict(current=300, previous=-20, change=320, rate=None))
        self.assertContains(response, '同期为零')
        self.assertContains(response, '同期为负')

    def test_costs_missing_data_is_reported_per_metric_while_recorded_zero_is_kept(self):
        first = self.record_month('2026-10', 0, 0)
        second = self.record_month('2026-11', 0, None)
        self.record_people(first, 1)
        self.record_people(second, 1, at_end=None)

        response = self.client.get(reverse('costs'), {'mode': 'custom',
            'start_month': '2026-10', 'end_month': '2026-11'})

        self.assertContains(response, '待补齐')
        self.assertContains(response, '<th scope="col">数据说明</th>')
        department, = response.context['period_departments']
        self.assertEqual(department['cost'], 0)
        self.assertIsNone(department['revenue'])
        self.assertIsNone(department['per_cost'])
        self.assertIsNone(department['per_capita'])
        self.assertEqual(department['missing'], {'营收': ['2026-11'], '人数': ['2026-11']})

        missing_month = self.client.get(reverse('costs'), {'mode': 'quarter', 'month': '2026-11'})
        department, = missing_month.context['period_departments']
        self.assertIsNone(department['cost'])
        self.assertEqual(department['missing']['费用'], ['2026-12'])

    def test_costs_zero_people_keeps_amounts_without_dividing_by_zero(self):
        period = self.record_month('2026-11', 0, 0)
        employee = m.Employee.objects.create(number='NONACTIVE', name='员工')
        m.Assignment.objects.create(period=period, organization=self.org, employee=employee,
            position='销售', grade='P1', at_start=False, at_end=False)

        response = self.client.get(reverse('costs'), {'month': '2026-11'})

        self.assertContains(response, '周期平均人数为 0')
        department, = response.context['period_departments']
        self.assertEqual((department['revenue'], department['cost'], department['average']), (0, 0, 0))
        self.assertIsNone(department['per_capita'])
        self.assertIsNone(department['per_cost'])
        self.assertEqual(department['missing'], {})
