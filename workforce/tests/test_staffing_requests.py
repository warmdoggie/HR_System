from datetime import date, datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command, get_commands, CommandError
from django.test import TestCase
from django.utils import timezone

from workforce.models import (Audit, Period, Plan, Recruitment, RevenueTeamAccess, StaffingApproval,
                              StaffingDepartment, StaffingRequest, StaffingRoster)
from workforce.staffing_history import change_rows


class StaffingRequestTests(TestCase):
    def setUp(self):
        self.enterContext(patch('django.utils.timezone.now',
                                return_value=timezone.make_aware(datetime(2026, 11, 20, 12))))
        self.user = get_user_model().objects.create_superuser('request-owner', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.payload = dict(kind='recruitment', department=self.department.pk, period=self.period.pk,
                            position='外贸业务员', count=2, reason='补充客户开发岗位', job_description='客户开发与订单跟进')
        StaffingApproval.objects.create(department=self.department, period=self.period, headcount=3,
            position_headcounts={'外贸业务员': 3}, basis='核定')
        StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=self.period.month, source='花名册', positions={'外贸业务员': 1})

    def test_materials_are_ready_without_changing_approved_or_reserved_headcount(self):
        before = (list(Plan.objects.values()), list(Recruitment.objects.values()))
        response = self.client.post('/headcount/requests/', self.payload)
        self.assertEqual(response.status_code, 201, response.content[:200])
        self.assertEqual(response.json()['status'], '待人事执行')
        self.assertEqual(self.client.post('/headcount/requests/', dict(self.payload, kind='overstaffing')).status_code, 400)
        model = apps.get_model('workforce', 'StaffingRequest')
        self.assertEqual(model.objects.filter(department=self.department, count=2, status='ready').count(), 1)
        self.assertEqual(before, (list(Plan.objects.values()), list(Recruitment.objects.values())))

    def test_invalid_request_does_not_save(self):
        for values in [dict(count=0), dict(count=-1), dict(kind='approved'), dict(position=' '), dict(reason='')]:
            response = self.client.post('/headcount/requests/', dict(self.payload, **values))
            self.assertEqual(response.status_code, 400)
        self.assertEqual(apps.get_model('workforce', 'StaffingRequest').objects.count(), 0)

    def test_closed_month_cannot_receive_requests(self):
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.client.post('/headcount/requests/', self.payload).status_code, 400)

    def test_team_permissions_are_checked_against_posted_department(self):
        user = get_user_model().objects.create_user('request-team-member')
        RevenueTeamAccess.objects.create(user=user, team=self.department.team)
        self.client.force_login(user)
        self.assertEqual(self.client.post('/headcount/requests/', self.payload).status_code, 201)
        other = StaffingDepartment.objects.exclude(team=self.department.team).first()
        self.assertEqual(self.client.post('/headcount/requests/', dict(self.payload, department=other.pk)).status_code, 403)

    def test_dashboard_has_centered_application_dialog(self):
        response = self.client.get(f'/headcount/planning/?team={self.department.team_id}&month=2026-11')
        self.assertContains(response, '提交招聘材料')
        self.assertContains(response, '编制调整申请')
        self.assertContains(response, '<dialog')

    def test_both_request_kinds_appear_once_with_details_and_return_a_live_change(self):
        for kind, label in [('recruitment', '招聘申请')]:
            response = self.client.post('/headcount/requests/', dict(self.payload, kind=kind))
            self.assertEqual(response.status_code, 201)
            application = StaffingRequest.objects.get(pk=response.json()['id'])
            rows = change_rows(self.user, self.period, date(2026, 12, 1), [self.department.pk])
            matches = [event for event in rows[self.department.pk] if event['id'] == f'request-{application.pk}']
            self.assertEqual(len(matches), 1)
            event = matches[0]
            self.assertEqual(event['actor'], 'request-owner')
            self.assertEqual(event['name'], '外贸业务员')
            for value in [label, f'#{application.pk}', '2 人', '待人事执行', '2026-11', '补充客户开发岗位']:
                self.assertIn(value, event['summary'])
            self.assertEqual(response.json()['change'], event)
            self.assertEqual(event['department_id'], self.department.pk)

    def test_existing_request_without_audit_is_visible_only_from_its_submission_date(self):
        application = StaffingRequest.objects.create(**dict(self.payload, department=self.department,
            period=self.period), created_by=self.user)
        StaffingRequest.objects.filter(pk=application.pk).update(
            created_at=timezone.make_aware(datetime(2026, 11, 12, 10)))
        self.assertEqual(change_rows(self.user, self.period, date(2026, 11, 11), [self.department.pk])[self.department.pk], [])
        events = change_rows(self.user, self.period, date(2026, 11, 12), [self.department.pk])[self.department.pk]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['date'], '2026-11-12')
        december = Period.objects.create(month=date(2026, 12, 1))
        self.assertEqual(len(change_rows(self.user, december, date(2026, 12, 1), [self.department.pk])[self.department.pk]), 1)

    def test_request_history_does_not_expose_other_teams(self):
        self.client.post('/headcount/requests/', self.payload)
        other = StaffingDepartment.objects.get(name='TikTok渠道部')
        self.client.post('/headcount/requests/', dict(self.payload, department=other.pk, reason='其他团队的申请原因'))
        viewer = get_user_model().objects.create_user('request-history-viewer')
        RevenueTeamAccess.objects.create(user=viewer, team=self.department.team)
        rows = change_rows(viewer, self.period, date(2026, 12, 1), [self.department.pk, other.pk])
        self.assertEqual(len(rows[self.department.pk]), 1)
        self.assertEqual(rows[other.pk], [])

    def test_requests_and_personnel_changes_sort_together_even_at_the_same_time(self):
        response = self.client.post('/headcount/requests/', self.payload)
        application = StaffingRequest.objects.get(pk=response.json()['id'])
        Audit.objects.create(user=self.user, action='补充人员登记', detail=dict(
            effective_on=timezone.localdate().isoformat(), after=dict(department=self.department.pk, name='同日登记员')))
        Audit.objects.filter(action='补充人员登记').update(created_at=application.created_at)
        events = change_rows(self.user, self.period, date(2026, 12, 1), [self.department.pk])[self.department.pk]
        self.assertEqual(len(events), 2)
        self.assertEqual({event['name'] for event in events}, {'同日登记员', '外贸业务员'})


class StaffingRosterTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('roster-owner', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='国际站渠道部')

    def test_roster_positions_replace_demo_position_and_never_invent_position_budgets(self):
        self.assertIn('staffingroster', apps.all_models['workforce'])
        model = apps.get_model('workforce', 'StaffingRoster')
        model.objects.create(department=self.department, period=self.period, as_of=date(2026, 11, 12),
                             source='花名册.xlsx', positions={'国际站运营主管': 1, '国际站运营': 2})
        response = self.client.get(f'/headcount/planning/?team={self.department.team_id}&department={self.department.pk}&month=2026-11')
        row = next(x for x in response.context['staffing_dashboard']['departments'] if x['id'] == self.department.pk)
        self.assertEqual(row['actual'], 3)
        self.assertEqual(row['jobs'], [dict(name='国际站运营', actual=2, approved=None),
                                      dict(name='国际站运营主管', actual=1, approved=None)])
        self.assertEqual(row['group'], '渠道运营部')
        # A real roster must not leave fabricated demo headcounts elsewhere in this team.
        unmatched = self.client.get('/headcount/planning/?division=业务客户事业部&month=2026-11')
        sales = next(x for x in unmatched.context['staffing_dashboard']['departments'] if x['name'] == '美洲业务组')
        self.assertIsNone(sales['actual'])
        self.assertEqual(sales['jobs'], [])
        previous = Period.objects.create(month=date(2026, 10, 1))
        response = self.client.get(f'/headcount/planning/?team={self.department.team_id}&department={self.department.pk}&month={previous}')
        row = next(x for x in response.context['staffing_dashboard']['departments'] if x['id'] == self.department.pk)
        self.assertNotEqual(row['actual'], 3)

    def test_roster_is_not_disclosed_to_an_unscoped_account(self):
        self.assertIn('staffingroster', apps.all_models['workforce'])
        apps.get_model('workforce', 'StaffingRoster').objects.create(
            department=self.department, period=self.period, as_of=date(2026, 11, 12),
            source='花名册.xlsx', positions={'未授权岗位': 99})
        self.client.force_login(get_user_model().objects.create_user('roster-outsider'))
        response = self.client.get(f'/headcount/planning/?team={self.department.team_id}&month=2026-11')
        self.assertNotContains(response, '未授权岗位')

    def test_import_uses_second_level_departments_and_only_keeps_aggregate_positions(self):
        self.assertIn('import_staffing_roster', get_commands())
        from openpyxl import Workbook
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'roster.xlsx'
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(['姓名', '一级组织', '部门', '岗位', '员工状态'])
            sheet.append(['不要保存的姓名', '业务客户事业部', '求知业务组L0', '外贸业务助理', '在职'])
            sheet.append(['不要保存的姓名乙', '业务客户事业部', '求知业务组L0', '外贸业务助理', '试用'])
            sheet.append(['待离职姓名', '业务客户事业部', '求知业务组L0', '外贸业务助理', '待离职'])
            sheet.append(['未填岗位姓名', '杭州TK项目部', 'TikTok项目部', '', '在职'])
            existing = StaffingDepartment.objects.create(team=self.department.team, name='求知业务组L0', group='历史组织名称')
            workbook.save(path)
            output = StringIO()
            options = dict(month='2026-11', as_of='2026-11-12', stdout=output)
            call_command('import_staffing_roster', str(path), **options)
            model = apps.get_model('workforce', 'StaffingRoster')
            self.assertEqual(model.objects.count(), 0)
            for _ in range(2):
                call_command('import_staffing_roster', str(path), commit=True, **options)
            self.assertEqual(model.objects.count(), 2)
            roster = model.objects.get(department__name='求知业务组L0')
            self.assertEqual(roster.first_organization, '业务客户事业部')
            existing.refresh_from_db()
            self.assertEqual(existing.group, '历史组织名称')
            self.assertEqual(roster.department.team.name, '义乌 toB')
            self.assertEqual(roster.positions, {'外贸业务助理': 2})
            self.assertNotIn('姓名', str(list(model.objects.values())))
            self.assertEqual(model.objects.get(department__name='TikTok项目部').positions, {'岗位待确认': 1})
            sheet.append(['同名部门员工', '产品项目事业部', '求知业务组L0', '产品开发', '在职'])
            workbook.save(path)
            before = list(model.objects.values())
            with self.assertRaisesMessage(CommandError, '分属多个一级组织'):
                call_command('import_staffing_roster', str(path), commit=True, **options)
            self.assertEqual(before, list(model.objects.values()))
