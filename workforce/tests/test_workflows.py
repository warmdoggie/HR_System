import io
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.core.exceptions import ValidationError

from workforce.models import (Access, Assignment, Audit, Budget, BusinessAllocation, CostLine,
                              Employee, Organization, Output, Period, PersonnelMovement, Plan,
                              Recruitment, StaffingMember, StaffingRequest, Target)
from workforce.services import commit_import, preview_import


class WorkflowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('bp', password='long-test-password')
        self.org = Organization.objects.create(code='EC', name='电商')
        Access.objects.create(user=self.user, organization=self.org, salary=True)
        self.period = Period.objects.create(month=date(2026, 10, 1))
        self.employee = Employee.objects.create(number='E01', name='=1+1')
        self.assignment = Assignment.objects.create(employee=self.employee, period=self.period,
                                      organization=self.org, position='运营', grade='L2', at_start=True, at_end=True, on_duty_days=20, required_days=20)
        self.plan = Plan.objects.create(organization=self.org, period=self.period, position='运营', grade='L2',
                                       headcount=2, approved=True)
        Budget.objects.create(plan=self.plan, amount=10000, version='V1')
        self.rows = [dict(source_system='PAY', source_id='001', month='2026-10', org_code='EC',
                         employee_no='E01', item='基本工资', amount='9000', kind='direct', note='')]
        self.client.force_login(self.user)

    def test_reports_reconcile_and_unset_targets_remain_unknown(self):
        from workforce import reports
        self.assertTrue(hasattr(reports, 'summary'), '缺少同口径经营汇总')
        commit_import(self.user, preview_import(self.user, self.rows)['batch_id'])
        Output.objects.create(organization=self.org, period=self.period, business='国际站', revenue=60000)
        data = reports.summary([self.org], self.period)
        self.assertEqual(data['cost'], Decimal('9000'))
        self.assertEqual(data['budget'], Decimal('10000'))
        self.assertEqual(data['available'], 1)
        self.assertEqual(data['per_capita'], Decimal('60000'))
        self.assertFalse(Target.objects.exists())

    def test_business_rounding_conserves_money_and_incomplete_ratios_are_pending(self):
        from workforce import reports
        self.assertTrue(hasattr(reports, 'business_rows'), '缺少业务投入对账')
        self.rows[0]['amount'] = '100.01'
        commit_import(self.user, preview_import(self.user, self.rows)['batch_id'])
        BusinessAllocation.objects.create(assignment=self.assignment, business='A', ratio=Decimal('.3333'))
        data = reports.business_rows([self.org], self.period)
        self.assertEqual(data['pending'], Decimal('100.01'))
        BusinessAllocation.objects.create(assignment=self.assignment, business='B', ratio=Decimal('.6667'))
        data = reports.business_rows([self.org], self.period)
        self.assertEqual(data['pending'], 0)
        self.assertEqual(sum(r['cost'] for r in data['rows']), Decimal('100.01'))
        self.assertEqual(data['people'], 1)

    def test_legacy_headcount_get_redirects_without_executing_actions(self):
        response = self.client.get('/headcount/', dict(month='2026-10', action='reserve',
            plan=self.plan.pk, count=1, reason='补岗'))
        self.assertRedirects(response,
                             '/headcount/planning/?month=2026-10&org=', fetch_redirect_response=False)
        self.assertFalse(Recruitment.objects.exists())

    def test_legacy_reservation_post_is_rejected_without_creating_recruitment(self):
        audit_count = Audit.objects.count()
        response = self.client.post('/headcount/?month=2026-10', dict(action='reserve',
            plan=self.plan.pk, count=1, reason='绕过新招聘流程'))
        self.assertEqual(response.status_code, 405)
        self.assertFalse(Recruitment.objects.exists())
        self.assertFalse(StaffingRequest.objects.exists())
        self.assertEqual(Audit.objects.count(), audit_count)

    def test_legacy_cancel_post_is_rejected_without_changing_historical_reservation(self):
        recruitment = Recruitment.objects.create(plan=self.plan, count=1, remaining=1,
            reason='历史招聘记录', created_by=self.user)
        audit_count = Audit.objects.count()
        response = self.client.post('/headcount/?month=2026-10', dict(action='cancel', request=recruitment.pk))
        self.assertEqual(response.status_code, 405)
        recruitment.refresh_from_db()
        self.assertEqual((recruitment.status, recruitment.remaining), ('reserved', 1))
        self.assertEqual(Audit.objects.count(), audit_count)

    def test_legacy_onboard_post_is_rejected_even_for_superuser_without_creating_people(self):
        recruitment = Recruitment.objects.create(plan=self.plan, count=1, remaining=1,
            reason='历史招聘记录', created_by=self.user)
        admin = get_user_model().objects.create_superuser('legacy-admin', password=None)
        self.client.force_login(admin)
        audit_count = Audit.objects.count()
        response = self.client.post('/headcount/?month=2026-10', dict(action='onboard',
            request=recruitment.pk, number='E02', name='未经新流程入职'))
        self.assertEqual(response.status_code, 405)
        recruitment.refresh_from_db()
        self.assertEqual((recruitment.status, recruitment.remaining), ('reserved', 1))
        self.assertFalse(Employee.objects.filter(number='E02').exists())
        self.assertEqual(Assignment.objects.count(), 1)
        self.assertFalse(StaffingMember.objects.exists())
        self.assertFalse(PersonnelMovement.objects.exists())
        self.assertEqual(Audit.objects.count(), audit_count)

    def test_csv_preview_then_commit_and_export_permission(self):
        content = ('source_system,source_id,month,org_code,employee_no,item,amount,kind,note\n'
                   'PAY,001,2026-10,EC,E01,基本工资,9000,direct,\n').encode('utf-8-sig')
        upload = SimpleUploadedFile('pay.csv', content, content_type='text/csv')
        response = self.client.post('/imports/?month=2026-10', {'file': upload})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(CostLine.objects.count(), 0)
        preview = self.client.get(response.url)
        self.assertContains(preview, '确认入账')
        from workforce.models import ImportBatch
        result = self.client.post('/imports/?month=2026-10', {'action': 'commit', 'batch': ImportBatch.objects.get().pk})
        self.assertEqual(result.status_code, 302)
        self.assertEqual(CostLine.objects.count(), 1)
        export = self.client.get('/costs/export/?month=2026-10')
        self.assertEqual(export.status_code, 200)
        self.assertIn("'=1+1", export.content.decode('utf-8-sig'))
        Access.objects.filter(user=self.user).update(salary=False)
        self.assertEqual(self.client.get('/costs/export/?month=2026-10').status_code, 403)

    def test_target_accepts_blank_and_no_login_cannot_access(self):
        response = self.client.post('/targets/?month=2026-10', {'organization': self.org.pk, 'metric': 'per_capita',
                                                             'value': '', 'basis': '调研后补充'})
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(Target.objects.get().value)
        self.client.logout()
        self.assertEqual(self.client.get('/costs/').status_code, 302)

    def test_missing_organization_budget_is_not_reported_as_complete(self):
        from workforce import reports
        other = Organization.objects.create(code='FN', name='财务')
        self.assertIsNone(reports.summary([self.org, other], self.period)['budget'])
        self.plan.approved = False
        self.plan.save()
        self.assertIsNone(reports.summary([self.org], self.period)['budget'])

    def test_admin_model_validation_rejects_closed_month_and_historical_transfer(self):
        commit_import(self.user, preview_import(self.user, self.rows)['batch_id'])
        other = Organization.objects.create(code='FN', name='财务')
        self.assignment.organization = other
        with self.assertRaises(ValidationError):
            self.assignment.full_clean()
        self.period.closed = True
        self.period.save()
        for obj in [Output(organization=self.org, period=self.period, business='新业务', revenue=1),
                    Budget(plan=self.plan, amount=10, version='closed'),
                    BusinessAllocation(assignment=self.assignment, business='关闭后分配', ratio=1)]:
            with self.subTest(model=type(obj).__name__), self.assertRaises(ValidationError):
                obj.full_clean()

    def test_bad_month_and_closed_target_produce_user_facing_response(self):
        self.assertEqual(self.client.get('/?month=bad').status_code, 400)
        self.period.closed = True
        self.period.save()
        response = self.client.post('/targets/?month=2026-10', {'organization': self.org.pk, 'metric': 'revenue',
                                                              'value': '100', 'basis': '关账后提交'})
        self.assertContains(response, '已关账')
        self.assertFalse(Target.objects.exists())

    def test_no_salary_data_leaks_through_preview_after_revocation(self):
        result = preview_import(self.user, self.rows)
        Access.objects.filter(user=self.user).update(salary=False)
        self.assertEqual(self.client.get(f'/imports/?batch={result["batch_id"]}').status_code, 403)
        self.assertEqual(self.client.post('/imports/', {'action': 'commit', 'batch': result['batch_id']}).status_code, 403)
        self.assertEqual(CostLine.objects.count(), 0)

    def test_business_cost_remains_pending_when_snapshot_is_missing(self):
        from workforce import reports
        commit_import(self.user, preview_import(self.user, self.rows)['batch_id'])
        self.assignment.delete()
        data = reports.business_rows([self.org], self.period)
        self.assertEqual(data['cost'], Decimal('9000'))
        self.assertEqual(data['pending'], Decimal('9000'))

    def test_https_proxy_and_healthcheck(self):
        from django.test import override_settings
        with override_settings(SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https')):
            self.assertEqual(self.client.get('/login/', HTTP_X_FORWARDED_PROTO='https').status_code, 200)
            self.assertEqual(self.client.get('/health/').status_code, 200)

    def test_all_working_pages_render_with_missing_optional_data(self):
        for path in ['/', '/targets/', '/headcount/planning/', '/budgets/', '/imports/', '/costs/',
                     '/analysis/?dimension=organization', '/analysis/?dimension=time',
                     '/analysis/?dimension=people', '/analysis/?dimension=cost', '/analysis/?dimension=business']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_business_drilldown_shows_allocated_person_amount_and_source_link(self):
        commit_import(self.user, preview_import(self.user, self.rows)['batch_id'])
        BusinessAllocation.objects.create(assignment=self.assignment, business='国际站', ratio=Decimal('.6'))
        BusinessAllocation.objects.create(assignment=self.assignment, business='独立站', ratio=Decimal('.4'))
        response = self.client.get('/analysis/?month=2026-10&dimension=business&business=国际站')
        self.assertContains(response, '5,400.00')
        self.assertContains(response, '/people/')
        response = self.client.get('/costs/?month=2026-10&item=福利')
        self.assertNotContains(response, 'PAY / 001')
