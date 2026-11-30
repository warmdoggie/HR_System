from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Access, CostLine, Employee, ImportBatch, Organization, Period


class CostLedgerTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('ledger')
        self.org = Organization.objects.create(code='A', name='交付部')
        Access.objects.create(user=self.user, organization=self.org, salary=True)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.employee = Employee.objects.create(number='E01', name='孙诺桐')
        self.batch = ImportBatch.objects.create(owner=self.user)
        self.client.force_login(self.user)

    def line(self, amount, item='基本工资', **changes):
        return CostLine.objects.create(**(dict(
            source_system='PAY', source_id=str(CostLine.objects.count()),
            period=self.period, organization=self.org, employee=self.employee,
            item=item, amount=amount, kind='direct', batch=self.batch, source_row=1,
        ) | changes))

    def test_person_has_one_row_with_all_items_and_adjustments_before_pagination(self):
        for _ in range(51):
            self.line('100')
        self.line('-50')
        self.line('200', '共享费用', kind='shared')
        response = self.client.get('/costs/?month=2026-11')
        self.assertContains(response, '孙诺桐', count=1)
        self.assertEqual(response.context['lines'].paginator.count, 1)
        self.assertContains(response, '5,050.00')
        self.assertContains(response, '5,250.00')

    def test_same_names_stay_separate_and_cross_org_person_is_one_row(self):
        other = Organization.objects.create(code='B', name='支持部')
        Access.objects.create(user=self.user, organization=other, salary=True)
        same_name = Employee.objects.create(number='E02', name='孙诺桐')
        self.line('100')
        self.line('50', organization=other)
        self.line('300', employee=same_name)
        self.line('20', employee=None)
        self.line('30', employee=None, organization=other)
        response = self.client.get('/costs/?month=2026-11')
        self.assertEqual(response.context['lines'].paginator.count, 4)
        self.assertContains(response, '孙诺桐', count=2)
        self.assertContains(response, '150.00')
        self.assertContains(response, '<span class="tag pending">待分摊到人</span>', count=2, html=True)

    def test_filters_apply_before_aggregation_and_preserve_scope(self):
        self.line('100', source_id='salary')
        self.line('20', '福利', source_id='benefit')
        hidden = Organization.objects.create(code='X', name='未授权')
        self.line('999', organization=hidden)
        for query in ['q=salary', 'item=基本工资', 'kind=direct&item=基本工资', 'q=E01&item=基本工资']:
            response = self.client.get('/costs/?month=2026-11&' + query)
            self.assertContains(response, '100.00')
            self.assertNotContains(response, '999.00')
            self.assertEqual(response.context['lines'].paginator.count, 1)
        self.assertEqual(self.client.get('/costs/?q=missing').context['lines'].paginator.count, 0)
