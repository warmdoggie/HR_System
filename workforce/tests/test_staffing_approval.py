from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Period, RevenueGoal, StaffingDepartment, StaffingRoster, StaffingWorksheet


class StaffingApprovalTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('approval-owner', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.sales = StaffingDepartment.objects.get(name='美洲业务组')
        self.goal = RevenueGoal.objects.create(unit=self.sales.revenue_unit, period=self.period,
            value=2000000, per_capita_value=200000)
        worksheet = StaffingWorksheet.objects.get(department=self.sales)
        worksheet.inputs['headcount_source'] = 'calculated'
        worksheet.save()
        self.support = StaffingDepartment.objects.create(name='编制验证支持组', group='业务客户事业部',
            team=self.sales.team, method='ratio')
        for department in [self.sales, self.support]:
            StaffingRoster.objects.create(department=department, period=self.period, as_of=date(2026, 11, 12),
                source='测试', first_organization='业务客户事业部', positions={'业务员': 3})

    def row(self, department, month='2026-11'):
        response = self.client.get(f'/headcount/planning/?department={department.pk}&month={month}')
        return next(row for row in response.context['staffing_dashboard']['departments'] if row['id'] == department.pk)

    def test_legacy_worksheet_count_is_not_an_approved_quota(self):
        department = StaffingDepartment.objects.get(name='仓库管理组')
        row = self.row(department)
        self.assertEqual(row['suggested'], 12)
        self.assertIsNone(row['approved'])

    def test_correction_removes_legacy_copies_without_changing_worksheets(self):
        from django.apps import apps
        from importlib import import_module
        from workforce.models import StaffingApproval
        before = list(StaffingWorksheet.objects.order_by('pk').values())
        migration = import_module('workforce.migrations.0025_staffing_approval')
        migration.preserve_manual_approvals(apps, None)
        self.assertEqual(StaffingApproval.objects.count(), 3)
        correction = import_module('workforce.migrations.0026_correct_legacy_staffing_approvals')
        correction.remove_legacy_approvals(apps, None)
        self.assertFalse(StaffingApproval.objects.exists())
        self.assertEqual(list(StaffingWorksheet.objects.order_by('pk').values()), before)

    def test_correction_preserves_explicit_approval_and_its_history(self):
        from django.apps import apps
        from importlib import import_module
        from workforce.models import StaffingApproval, StaffingRevision
        StaffingApproval.objects.create(department=self.sales, period=self.period, headcount=8,
            basis='负责人核定')
        legacy = import_module('workforce.migrations.0025_staffing_approval')
        legacy.preserve_manual_approvals(apps, None)
        hr = StaffingWorksheet.objects.get(key='hr')
        # An explicit confirmation can have the same number and basis as the old copy.
        StaffingRevision.objects.create(worksheet=hr, version=1, user=self.owner,
            before={}, after={'approval': {'period': '2026-11', 'headcount': 4}})
        before = list(StaffingRevision.objects.order_by('pk').values())
        correction = import_module('workforce.migrations.0026_correct_legacy_staffing_approvals')
        correction.remove_legacy_approvals(apps, None)
        self.assertEqual(StaffingApproval.objects.count(), 2)
        self.assertEqual(self.row(self.sales)['approved'], 8)
        self.assertEqual(StaffingApproval.objects.get(department=hr.department).headcount, 4)
        self.assertEqual(list(StaffingRevision.objects.order_by('pk').values()), before)


class StaffingApprovalEditingTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('approval-editor', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.url = '/headcount/approvals/'
        self.payload = dict(department=self.department.pk, period=self.period.pk,
                            headcount='8', basis='负责人确认月度开放人数', version='')

    def row(self):
        response = self.client.get('/headcount/planning/',
            dict(department=self.department.pk, month='2026-11'))
        return next(row for row in response.context['staffing_dashboard']['departments']
                    if row['id'] == self.department.pk)

    def test_save_updates_monthly_quota_without_changing_measurement_or_jobs(self):
        from workforce.models import StaffingApproval, Plan, Audit
        before = (list(StaffingWorksheet.objects.order_by('pk').values()), list(Plan.objects.values()))
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, 200)
        saved = StaffingApproval.objects.get(department=self.department, period=self.period)
        self.assertEqual((saved.headcount, saved.basis), (8, '负责人确认月度开放人数'))
        self.assertEqual(self.row()['approved'], 8)
        self.assertEqual(before, (list(StaffingWorksheet.objects.order_by('pk').values()), list(Plan.objects.values())))
        audit = Audit.objects.get(action='调整核定编制')
        self.assertEqual(audit.user, self.owner)
        self.assertIsNone(audit.detail['before']['headcount'])
        self.assertEqual(audit.detail['after']['headcount'], 8)

    def test_zero_can_be_saved_and_stale_edits_cannot_overwrite_it(self):
        from workforce.models import StaffingApproval
        self.assertEqual(self.client.post(self.url, dict(self.payload, headcount='0')).status_code, 200)
        row = self.row()
        self.assertTrue(row['approval_editable'])
        self.assertTrue(row['approval_version'])
        self.assertEqual(StaffingApproval.objects.get(department=self.department, period=self.period).headcount, 0)
        response = self.client.post(self.url, dict(self.payload, version=row['approval_version']))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(StaffingApproval.objects.get(department=self.department, period=self.period).headcount, 8)
        self.assertEqual(self.client.post(self.url, dict(self.payload, version=row['approval_version'])).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 400)
        self.assertEqual(self.row()['approved'], 8)

    def test_direct_reduction_requires_approval_even_with_vacancies(self):
        from workforce.models import Audit, StaffingApproval
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 200)
        version = self.row()['approval_version']
        for headcount in ['7', '0']:
            response = self.client.post(self.url, dict(self.payload, headcount=headcount,
                version=version, allow_reduction='1', adjustment='1'))
            self.assertEqual(response.status_code, 400)
            self.assertIn('减编申请', response.json()['error'])
        self.assertEqual(StaffingApproval.objects.get(department=self.department).headcount, 8)
        self.assertEqual(Audit.objects.filter(action='调整核定编制').count(), 1)

    def test_new_month_cannot_bypass_inherited_quota_reduction_approval(self):
        from workforce.models import StaffingApproval
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 200)
        december = Period.objects.create(month=date(2026, 12, 1))
        response = self.client.post(self.url, dict(self.payload, period=december.pk, headcount='3',
            version=f'{StaffingApproval.objects.get().pk}:{self.row()["approval_version"]}'))
        self.assertEqual(response.status_code, 400)
        self.assertIn('减编申请', response.json()['error'])
        self.assertFalse(StaffingApproval.objects.filter(period=december).exists())

    def test_first_real_approval_can_replace_a_larger_demo_quota(self):
        from workforce.models import StaffingApproval
        StaffingApproval.objects.create(department=self.department, period=self.period,
            headcount=20, basis='示例', is_demo=True)
        response = self.client.post(self.url, dict(self.payload, version=self.row()['approval_version']))
        self.assertEqual(response.status_code, 200)
        approval = StaffingApproval.objects.get(department=self.department)
        self.assertEqual(approval.headcount, 8)
        self.assertFalse(approval.is_demo)

    def test_invalid_inputs_never_create_an_approval(self):
        from workforce.models import StaffingApproval
        for change in [dict(headcount=''), dict(headcount='-1'), dict(headcount='1.5'),
                       dict(headcount='100001'), dict(basis=' '), dict(period='999999'), dict(department='999999')]:
            with self.subTest(change=change):
                self.assertEqual(self.client.post(self.url, dict(self.payload, **change)).status_code, 400)
        self.assertFalse(StaffingApproval.objects.exists())

    def test_closed_month_and_inactive_department_cannot_be_edited(self):
        from workforce.models import StaffingApproval
        self.period.closed = True
        self.period.save()
        self.assertFalse(self.row()['approval_editable'])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 400)
        self.period.closed = False
        self.period.save()
        self.department.is_active = False
        self.department.save()
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 400)
        self.assertFalse(StaffingApproval.objects.exists())

    def test_team_permissions_apply_to_the_posted_department(self):
        from workforce.models import RevenueTeamAccess, StaffingApproval
        editor = get_user_model().objects.create_user('approval-team-editor')
        self.client.force_login(editor)
        self.assertFalse(self.row()['approval_editable'])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 403)
        RevenueTeamAccess.objects.create(user=editor, team=self.department.team)
        self.assertTrue(self.row()['approval_editable'])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 200)
        other = StaffingDepartment.objects.get(name='TikTok渠道部')
        self.assertEqual(self.client.post(self.url, dict(self.payload, department=other.pk)).status_code, 403)
        self.assertEqual(StaffingApproval.objects.count(), 1)

    def test_months_stay_independent_and_changes_appear_in_history(self):
        from django.utils import timezone
        from workforce.staffing_history import change_rows
        december = Period.objects.create(month=date(2026, 12, 1))
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 200)
        page = self.client.get('/headcount/planning/', dict(department=self.department.pk, month='2026-12'))
        row = next(row for row in page.context['staffing_dashboard']['departments'] if row['id'] == self.department.pk)
        self.assertEqual(self.client.post(self.url, dict(self.payload, period=december.pk,
            headcount='9', version=row['approval_version'])).status_code, 200)
        self.assertEqual(self.row()['approved'], 8)
        events = change_rows(self.owner, self.period, timezone.localdate(), [self.department.pk])[self.department.pk]
        self.assertEqual(len(events), 1)
        self.assertIn('8 人', events[0]['summary'])
        self.assertIn('负责人确认月度开放人数', events[0]['summary'])
        self.assertEqual(events[0]['actor'], 'approval-editor')

    def test_get_is_read_only_and_unauthenticated_posts_require_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 302)

    def test_later_correction_to_an_earlier_month_remains_in_that_months_history(self):
        from workforce.staffing_history import change_rows
        october = Period.objects.create(month=date(2026, 10, 1))
        self.assertEqual(self.client.post(self.url, dict(self.payload, period=october.pk)).status_code, 200)
        events = change_rows(self.owner, october, date(2026, 10, 31), [self.department.pk])[self.department.pk]
        self.assertEqual(len(events), 1)
        self.assertIn('2026-10', events[0]['summary'])
        self.assertEqual(events[0]['name'], '美洲业务组')
        self.assertTrue(events[0]['date_known'])
