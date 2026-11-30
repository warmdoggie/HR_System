from datetime import date
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Audit, Employee, Period, RevenueGoal, RevenueTeamAccess, StaffingApproval, StaffingDepartment, StaffingMember, StaffingRoster


class StaffingDateTests(TestCase):
    def setUp(self):
        self.clock = patch('django.utils.timezone.localdate', return_value=date(2026, 11, 20))
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.owner = get_user_model().objects.create_superuser('date-owner', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.source = StaffingDepartment.objects.get(name='美洲业务组')
        self.target = StaffingDepartment.objects.get(name='欧洲业务组')
        StaffingApproval.objects.create(department=self.target, period=self.period, headcount=1, basis='调入名额')
        self.original = StaffingRoster.objects.create(department=self.source, period=self.period,
            as_of=date(2026, 11, 10), first_organization='业务客户事业部', source='测试花名册',
            people_initialized=True, positions={'业务员': 1})
        StaffingRoster.objects.create(department=self.target, period=self.period,
            as_of=date(2026, 11, 10), first_organization='业务客户事业部', source='测试花名册',
            people_initialized=True, positions={})
        employee = Employee.objects.create(number='D01', name='日期测试员')
        self.member = StaffingMember.objects.create(roster=self.original, employee=employee, name='日期测试员',
            position='业务员', business_level='L2', employee_number='D01')

    def move(self, **changes):
        payload = dict(action='update', period=self.period.pk, member=self.member.pk, version='0',
            change_kind='transfer', reason='测试人员调动',
            department=self.target.pk, name='日期测试员', position='销售支持', business_level='L3',
            employee_number='D01', effective_on='2026-11-12')
        return self.client.post('/headcount/people/', dict(payload, **changes))

    def rows(self, day):
        response = self.client.get('/headcount/planning/', dict(date=day, division='业务客户事业部'))
        self.assertEqual(response.status_code, 200)
        return response, {row['id']: row for row in response.context['staffing_dashboard']['departments']}

    def test_date_selector_and_move_keep_daily_people_states(self):
        self.assertEqual(self.move().status_code, 200)
        response, before = self.rows('2026-11-11')
        self.assertEqual(before[self.source.pk]['people'][0]['position'], '业务员')
        self.assertEqual(before[self.source.pk]['actual'], 1)
        self.assertFalse(before[self.source.pk]['can_edit'])
        self.assertEqual(before[self.target.pk]['actual'], 0)
        self.assertContains(response, 'type="date" name="date"')
        self.assertNotContains(response, 'name="month" id="sd-month"')
        self.assertContains(response, '变动记录')
        _, after = self.rows('2026-11-12')
        self.assertEqual(after[self.source.pk]['actual'], 0)
        person = after[self.target.pk]['people'][0]
        self.assertEqual((person['name'], person['position'], person['level']), ('日期测试员', '销售支持', 'L3'))

    def test_change_record_contains_date_actor_and_frozen_before_after(self):
        self.assertEqual(self.move().status_code, 200)
        audit = Audit.objects.get(action='调整编制人员')
        self.assertEqual(audit.detail.get('effective_on'), '2026-11-12')
        self.assertEqual(audit.user, self.owner)
        self.assertEqual(audit.detail['before']['employee_number'], 'D01')
        self.assertEqual(audit.detail['before']['department_name'], self.source.name)
        _, rows = self.rows('2026-11-12')
        event = rows[self.target.pk]['changes'][0]
        self.assertEqual((event['date'], event['actor'], event['name']), ('2026-11-12', 'date-owner', '日期测试员'))
        self.assertIn('美洲业务组', event['summary'])
        self.assertIn('欧洲业务组', event['summary'])
        self.assertEqual(rows[self.source.pk]['changes'][0]['id'], event['id'])

    def test_daily_snapshot_updates_do_not_erase_each_operation(self):
        self.assertEqual(self.move().status_code, 200)
        self.assertEqual(self.move(version='1', position='业务主管').status_code, 200)
        _, rows = self.rows('2026-11-12')
        self.assertEqual(len(rows[self.target.pk]['changes']), 2)
        self.assertEqual(rows[self.target.pk]['people'][0]['position'], '业务主管')
        self.assertIn('staffingrosterday', apps.all_models['workforce'])
        model = apps.get_model('workforce', 'StaffingRosterDay')
        self.assertEqual(model.objects.filter(roster__department=self.target, day='2026-11-12').count(), 1)

    def test_changes_from_previous_month_remain_visible(self):
        self.assertEqual(self.move().status_code, 200)
        Period.objects.create(month=date(2026, 12, 1))
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 20)):
            _, rows = self.rows('2026-12-01')
        self.assertEqual(rows[self.target.pk]['changes'][0]['date'], '2026-11-12')

    def test_unrecorded_dates_do_not_show_current_people(self):
        RevenueGoal.objects.create(unit=self.source.revenue_unit, period=self.period, value=1000000, per_capita_value=100000)
        _, rows = self.rows('2026-11-09')
        self.assertIsNone(rows[self.source.pk]['actual'])
        self.assertIsNone(rows[self.source.pk]['approved'])
        self.assertEqual(rows[self.source.pk]['suggested'], 10)
        self.assertEqual(rows[self.source.pk]['people'], [])
        self.assertEqual(rows[self.source.pk]['changes'], [])

    def test_date_selection_still_allows_first_registration(self):
        department = StaffingDepartment.objects.get(name='产品研发部')
        response = self.client.get('/headcount/planning/', dict(date='2026-11-12', division='产品项目事业部'))
        row = next(row for row in response.context['staffing_dashboard']['departments'] if row['id'] == department.pk)
        self.assertTrue(row['can_edit'])

    def test_import_cannot_delete_a_previous_day_snapshot(self):
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from django.core.management import call_command, CommandError
        from openpyxl import Workbook
        self.original.positions = {}
        self.original.save()
        self.member.delete()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'source.xlsx'
            workbook = Workbook()
            workbook.active.append(['一级组织', '部门', '岗位', '员工状态'])
            workbook.active.append(['产品项目事业部', '产品研发部', '研发', '在职'])
            workbook.save(path)
            call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-10', commit=True, stdout=StringIO())
            with self.assertRaises(CommandError):
                call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-12', commit=True, stdout=StringIO())
            model = apps.get_model('workforce', 'StaffingRosterDay')
            self.assertTrue(model.objects.filter(day='2026-11-10').exists())

    def test_invalid_effective_dates_and_out_of_order_changes_are_atomic(self):
        for day in ['2026-10-31', '2026-11-21', '2026-11-09']:
            self.assertEqual(self.move(effective_on=day).status_code, 400)
        self.assertEqual(self.move(effective_on='2026-11-13').status_code, 200)
        self.assertEqual(self.move(effective_on='2026-11-12', version='1').status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.version, 1)
        self.assertEqual(Audit.objects.filter(action='调整编制人员').count(), 1)

    def test_history_cannot_disclose_other_teams(self):
        other = StaffingDepartment.objects.get(name='TikTok渠道部')
        StaffingApproval.objects.create(department=other, period=self.period, headcount=1, basis='调入名额')
        StaffingRoster.objects.create(department=other, period=self.period, as_of=self.period.month,
            source='花名册', people_initialized=True)
        self.assertEqual(self.move(department=other.pk).status_code, 200)
        reader = get_user_model().objects.create_user('date-limited')
        RevenueTeamAccess.objects.create(user=reader, team=self.source.team)
        self.client.force_login(reader)
        response, rows = self.rows('2026-11-12')
        self.assertEqual(rows[self.source.pk]['changes'], [])
        self.assertNotIn('TikTok渠道部', str(response.context['staffing_dashboard']))
        self.assertEqual(self.client.get('/headcount/planning/?date=invalid').status_code, 400)
