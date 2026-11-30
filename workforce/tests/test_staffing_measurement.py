from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Audit, Period, RevenueGoal, RevenueTeamAccess, StaffingApproval, StaffingDepartment, StaffingWorksheet


class StaffingMeasurementTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('measurement-owner', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.sales = StaffingDepartment.objects.get(name='美洲业务组')
        self.department = StaffingDepartment.objects.create(name='测算支持组', team=self.sales.team,
            group='业务客户事业部', method='ratio')
        self.url = '/headcount/measurement/'
        self.payload = dict(department=self.department.pk, period=self.period.pk, method='ratio',
            business_people='83', support_ratio='12', basis='服务83名业务人员，按12%配置', version='', action='calculate')

    def row(self, department=None, month='2026-11'):
        department = department or self.department
        response = self.client.get('/headcount/planning/', dict(department=department.pk, month=month))
        self.assertEqual(response.status_code, 200)
        return next(row for row in response.context['staffing_dashboard']['departments'] if row['id'] == department.pk)

    def test_ratio_preview_rounds_up_without_saving(self):
        before = (Audit.objects.count(), list(StaffingWorksheet.objects.values()))
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['suggested'], 10)
        self.assertEqual(response.json()['raw'], '9.96')
        self.assertIn('83 人 × 12%', response.json()['equation'])
        self.assertIsNone(self.row()['suggested'])
        self.assertEqual(before, (Audit.objects.count(), list(StaffingWorksheet.objects.values())))

    def test_hours_preview_accounts_for_attendance(self):
        response = self.client.post(self.url, dict(self.payload, method='hours',
            work_hours='1800', person_hours='160', attendance='90'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['suggested'], 13)
        self.assertEqual(response.json()['raw'], '12.5')

    def test_save_updates_dashboard_and_keeps_approval_and_legacy_inputs(self):
        StaffingApproval.objects.create(department=self.department, period=self.period, headcount=8, basis='已核定')
        before = list(StaffingWorksheet.objects.values())
        response = self.client.post(self.url, dict(self.payload, action='save'))
        self.assertEqual(response.status_code, 200)
        row = self.row()
        self.assertEqual((row['suggested'], row['approved']), (10, 8))
        self.assertEqual(row['measurement']['inputs']['business_people'], '83')
        self.assertEqual(row['measurement']['basis'], self.payload['basis'])
        self.assertTrue(row['measurement']['version'])
        self.assertEqual(list(StaffingWorksheet.objects.values()), before)
        audit = Audit.objects.get(action='保存编制测算')
        self.assertEqual(audit.user, self.owner)
        self.assertEqual(audit.detail['after']['suggested'], 10)

    def test_months_keep_separate_parameters(self):
        december = Period.objects.create(month=date(2026, 12, 1))
        self.assertEqual(self.client.post(self.url, dict(self.payload, action='save')).status_code, 200)
        self.assertIsNone(self.row(month='2026-12')['suggested'])
        response = self.client.post(self.url, dict(self.payload, action='save', period=december.pk, business_people='100'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.row(month='2026-12')['suggested'], 12)
        self.assertEqual(self.row()['suggested'], 10)

    def test_method_can_change_and_stale_save_cannot_overwrite(self):
        self.assertEqual(self.client.post(self.url, dict(self.payload, action='save')).status_code, 200)
        version = self.row()['measurement']['version']
        response = self.client.post(self.url, dict(self.payload, action='save', version=version,
            method='hours', work_hours='1800', person_hours='160', attendance='90'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.row()['suggested'], 13)
        self.assertEqual(self.row()['measurement']['method'], 'hours')
        self.assertEqual(self.client.post(self.url, dict(self.payload, action='save', version=version)).status_code, 400)
        self.assertEqual(self.row()['suggested'], 13)

    def test_zero_demand_is_a_real_zero(self):
        for fields in [dict(business_people='0'), dict(support_ratio='0'),
                       dict(method='hours', work_hours='0', person_hours='160', attendance='100')]:
            with self.subTest(fields=fields):
                response = self.client.post(self.url, dict(self.payload, **fields))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['suggested'], 0)

    def test_incomplete_negative_and_invalid_denominators_are_rejected(self):
        for fields in [dict(business_people=''), dict(business_people='-1'), dict(business_people='1.5'),
                       dict(support_ratio='101'), dict(method='bad'), dict(action='bad'),
                       dict(method='hours', work_hours='1800', person_hours='0', attendance='90'),
                       dict(method='hours', work_hours='1800', person_hours='160', attendance='0'),
                       dict(method='hours', work_hours='1800', person_hours='160', attendance='101')]:
            with self.subTest(fields=fields):
                self.assertEqual(self.client.post(self.url, dict(self.payload, **fields)).status_code, 400)
        self.assertIsNone(self.row()['suggested'])

    def test_save_requires_basis_but_preview_does_not(self):
        self.assertEqual(self.client.post(self.url, dict(self.payload, basis='')).status_code, 200)
        self.assertEqual(self.client.post(self.url, dict(self.payload, basis=' ', action='save')).status_code, 400)

    def test_permissions_closed_month_and_inactive_department(self):
        viewer = get_user_model().objects.create_user('measurement-viewer')
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 403)
        RevenueTeamAccess.objects.create(user=viewer, team=self.department.team)
        self.assertEqual(self.client.post(self.url, dict(self.payload, action='save')).status_code, 200)
        self.period.closed = True
        self.period.save()
        self.assertFalse(self.row()['measurement_editable'])
        self.assertEqual(self.client.post(self.url, dict(self.payload, action='save')).status_code, 400)
        self.period.closed = False
        self.period.save()
        self.department.is_active = False
        self.department.save()
        self.assertEqual(self.client.post(self.url, dict(self.payload, action='save')).status_code, 400)

    def test_shared_department_requires_owner(self):
        self.department.team = None
        self.department.save()
        viewer = get_user_model().objects.create_user('measurement-shared-viewer')
        RevenueTeamAccess.objects.create(user=viewer, team=self.sales.team)
        self.client.force_login(viewer)
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 403)

    def test_linked_targets_stay_live_and_cannot_be_replaced(self):
        RevenueGoal.objects.create(unit=self.sales.revenue_unit, period=self.period,
            value=1000, per_capita_value=300)
        row = self.row(self.sales)
        self.assertEqual(row['suggested'], 4)
        self.assertEqual(row['measurement']['method'], 'revenue')
        self.assertEqual(row['measurement']['inputs']['revenue'], '1000.00')
        self.assertFalse(row['measurement_editable'])
        self.assertEqual(self.client.post(self.url, dict(self.payload, department=self.sales.pk, action='save')).status_code, 400)

    def test_dashboard_has_measurement_form_and_includes_empty_departments(self):
        response = self.client.get('/headcount/planning/', dict(department=self.department.pk, month='2026-11'))
        self.assertContains(response, 'data-measurement-form')
        self.assertContains(response, 'name="business_people"')
        self.assertContains(response, 'name="work_hours"')
        self.assertContains(response, '保存测算')
        self.assertIn(self.department.pk, [row['id'] for row in response.context['staffing_dashboard']['departments']])
