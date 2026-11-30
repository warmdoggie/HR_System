from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError, PermissionDenied
from django.test import TestCase

from workforce import models


class DomainTests(TestCase):
    def setUp(self):
        self.assertTrue(hasattr(models, 'Plan'), '缺少月度编制模型，无法控制招聘占编')
        self.user = get_user_model().objects.create_user('bp', password='test-password')
        self.org = models.Organization.objects.create(code='EC', name='电商运营部')
        self.other = models.Organization.objects.create(code='FN', name='财务部')
        models.Access.objects.create(user=self.user, organization=self.org, salary=True)
        self.period = models.Period.objects.create(month=date(2026, 10, 1))
        self.plan = models.Plan.objects.create(organization=self.org, period=self.period,
                                              position='运营', grade='L2', headcount=2, approved=True)
        self.employee = models.Employee.objects.create(number='E01', name='林晓')
        self.assignment = models.Assignment.objects.create(employee=self.employee, period=self.period,
                                        organization=self.org, position='运营', grade='L2')

    def test_capacity_blocks_overbooking_and_cancel_releases_slot(self):
        from workforce.services import reserve, cancel, capacity
        request = reserve(self.user, self.plan.pk, 1, '替补招聘')
        self.assertEqual(capacity(self.plan)['available'], 0)
        with self.assertRaisesMessage(ValidationError, '可招聘名额不足'):
            reserve(self.user, self.plan.pk, 1, '重复招聘')
        self.assertEqual(models.Recruitment.objects.count(), 1)
        cancel(self.user, request.pk)
        self.assertEqual(capacity(self.plan)['available'], 1)

    def test_draft_plan_and_foreign_scope_cannot_reserve(self):
        from workforce.services import reserve
        self.plan.approved = False
        self.plan.save()
        with self.assertRaisesMessage(ValidationError, '编制未批准'):
            reserve(self.user, self.plan.pk, 1, '申请')
        self.plan.organization = self.other
        self.plan.save()
        with self.assertRaises(PermissionDenied):
            reserve(self.user, self.plan.pk, 1, '越权申请')

    def test_onboarding_exchanges_reservation_for_assignment(self):
        from workforce.services import reserve, onboard, capacity
        request = reserve(self.user, self.plan.pk, 1, '入职')
        onboard(self.user, request.pk, 'E02', '周宁')
        totals = capacity(self.plan)
        self.assertEqual((totals['on_job'], totals['reserved'], totals['available']), (2, 0, 0))
        with self.assertRaises(ValidationError):
            onboard(self.user, request.pk, 'E03', '重复入职')

    def row(self, **changes):
        row = dict(source_system='PAY', source_id='001', month='2026-10', org_code='EC',
                   employee_no='E01', item='基本工资', amount='9000.00', kind='direct', note='')
        return row | changes

    def test_import_is_atomic_and_preserves_distinct_source_lines(self):
        from workforce.services import preview_import, commit_import
        bad = preview_import(self.user, [self.row(), self.row(source_id='002', employee_no='404')])
        self.assertTrue(bad['errors'])
        with self.assertRaises(ValidationError):
            commit_import(self.user, bad['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 0)
        good = preview_import(self.user, [self.row(), self.row(source_id='002', amount='500')])
        commit_import(self.user, good['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 2)
        self.assertEqual(sum(models.CostLine.objects.values_list('amount', flat=True)), Decimal('9500'))
        again = preview_import(self.user, [self.row()])
        self.assertEqual(again['duplicates'], 1)
        commit_import(self.user, again['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 2)

    def test_source_collision_closed_month_and_other_org_rejected(self):
        from workforce.services import preview_import, commit_import
        first = preview_import(self.user, [self.row()])
        commit_import(self.user, first['batch_id'])
        self.assertTrue(preview_import(self.user, [self.row(amount='9100')])['errors'])
        self.assertTrue(preview_import(self.user, [self.row(org_code='FN')])['errors'])
        self.period.closed = True
        self.period.save()
        self.assertTrue(preview_import(self.user, [self.row(source_id='003')])['errors'])

    def test_commit_revalidates_period_and_ownership(self):
        from workforce.services import preview_import, commit_import
        batch = preview_import(self.user, [self.row()])
        other_user = get_user_model().objects.create_user('other')
        with self.assertRaises(PermissionDenied):
            commit_import(other_user, batch['batch_id'])
        self.period.closed = True
        self.period.save()
        with self.assertRaises(ValidationError):
            commit_import(self.user, batch['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 0)

    def test_cost_stays_in_historical_org_and_target_null_is_not_zero(self):
        from workforce.services import preview_import, commit_import, target_result
        batch = preview_import(self.user, [self.row()])
        commit_import(self.user, batch['batch_id'])
        next_period = models.Period.objects.create(month=date(2026, 11, 1))
        models.Assignment.objects.create(employee=self.employee, period=next_period,
                            organization=self.other, position='财务', grade='L2')
        self.assertEqual(models.CostLine.objects.get().organization, self.org)
        self.assertIsNone(target_result(Decimal('300'), None))
        self.assertEqual(target_result(Decimal('300'), Decimal('600')), Decimal('50'))

    def test_salary_permission_and_page_scope_are_enforced(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get(f'/people/{self.employee.pk}/?month=2026-10').status_code, 200)
        models.Access.objects.filter(user=self.user).update(salary=False)
        self.assertEqual(self.client.get('/costs/?month=2026-10').status_code, 403)
        self.assertEqual(self.client.get(f'/people/{self.employee.pk}/?month=2026-10').status_code, 403)
        self.assertEqual(self.client.get('/?org=' + str(self.other.pk)).status_code, 403)
