from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection, close_old_connections
from django.test import TransactionTestCase

from workforce.models import Access, Assignment, CostLine, Employee, Organization, Period, Plan, Recruitment
from workforce.services import commit_import, preview_import, reserve


@skipUnless(connection.vendor == 'postgresql', '并发锁校验需使用PostgreSQL')
class ConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('bp')
        self.org = Organization.objects.create(code='EC', name='电商')
        Access.objects.create(user=self.user, organization=self.org, salary=True)
        self.period = Period.objects.create(month=date(2026, 10, 1))
        self.plan = Plan.objects.create(organization=self.org, period=self.period, position='运营', grade='L2', headcount=1, approved=True)

    def parallel(self, operation):
        barrier = Barrier(2)
        def run(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return operation(index)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    def test_two_simultaneous_requests_cannot_take_the_same_slot(self):
        def attempt(index):
            try:
                reserve(self.user, self.plan.pk, 1, '并发申请')
                return 'reserved'
            except ValidationError:
                return 'blocked'
        self.assertCountEqual(self.parallel(attempt), ['reserved', 'blocked'])
        self.assertEqual(Recruitment.objects.count(), 1)

    def test_simultaneous_batches_cannot_duplicate_a_source_record(self):
        employee = Employee.objects.create(number='E01', name='林晓')
        Assignment.objects.create(employee=employee, organization=self.org, period=self.period, position='运营', grade='L2')
        rows = [dict(source_system='PAY', source_id='001', month='2026-10', org_code='EC', employee_no='E01',
                     item='基本工资', amount='100', kind='direct', note='')]
        batches = [preview_import(self.user, rows)['batch_id'] for _ in range(2)]
        self.assertCountEqual(self.parallel(lambda i: commit_import(self.user, batches[i])), [1, 0])
        self.assertEqual(CostLine.objects.count(), 1)

    def test_native_cost_previews_cannot_both_apply_the_same_opening_balance(self):
        from workforce import importing
        from workforce.models import CostCategory, CostItem
        from workforce.tests.test_initial_batch import workbook
        category,_ = CostCategory.objects.get_or_create(code='1',defaults=dict(name='工资性收入',direct=True))
        CostItem.objects.get_or_create(code='1-1-01',defaults=dict(name='基本工资',category=category))
        employee = Employee.objects.create(number='E01',name='林晓')
        Assignment.objects.create(employee=employee,organization=self.org,period=self.period,position='运营',grade='L2')
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        batches = [importing.preview_workbook(self.user,workbook('人工成本明细导入模板',headers,
                   [['2026-10','EC','E01','林晓','1-1-01','基本工资',100,'工资表','否','B1','']]),'cost',self.period)['batch_id'] for _ in range(2)]
        def attempt(index):
            try:
                return commit_import(self.user,batches[index])
            except ValidationError:
                return 'stale'
        self.assertCountEqual(self.parallel(attempt),[1,'stale'])
        self.assertEqual(CostLine.objects.count(),1)
        self.assertEqual(CostLine.objects.get().amount,100)
