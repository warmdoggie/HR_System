from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase

from workforce.models import Audit, Employee, Period, Plan, RevenueTeamAccess, StaffingApproval, StaffingDepartment, StaffingRoster


class StaffingPeopleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('people-admin', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.target = StaffingDepartment.objects.get(name='欧洲业务组')
        self.url = '/headcount/people/'

    def register(self, **overrides):
        values = dict(action='register', period=self.period.pk, department=self.department.pk,
                      name='测试业务员', position='外贸业务员', business_level='L3', employee_number='')
        return self.client.post(self.url, dict(values, **overrides))

    def member_model(self):
        self.assertIn('staffingmember', apps.all_models['workforce'])
        return apps.get_model('workforce', 'StaffingMember')

    def test_register_updates_people_position_totals_and_keeps_approved_plans(self):
        before = list(Plan.objects.values())
        response = self.register()
        self.assertEqual(response.status_code, 201, response.content[:200])
        member = self.member_model().objects.get(pk=response.json()['id'])
        self.assertEqual((member.name, member.business_level), ('测试业务员', 'L3'))
        self.assertEqual(member.roster.positions, {'外贸业务员': 1})
        self.assertEqual(before, list(Plan.objects.values()))

    def test_group_can_be_added_under_department_without_inventing_a_budget(self):
        response = self.client.post(self.url, dict(action='department', period=self.period.pk,
            team=self.department.team_id, group='业务客户事业部', name='新增业务组'))
        self.assertEqual(response.status_code, 201, response.content[:200])
        department = StaffingDepartment.objects.get(pk=response.json()['department'])
        self.assertEqual(department.group, '业务客户事业部')
        self.assertEqual(StaffingRoster.objects.get(department=department, period=self.period).positions, {})

    def test_move_updates_both_groups_and_rejects_stale_edits(self):
        response = self.register(effective_on='2026-11-12')
        self.assertEqual(response.status_code, 201)
        model = self.member_model()
        member = model.objects.get(pk=response.json()['id'])
        old_roster = member.roster
        member.employee = Employee.objects.create(number='TRANSFER-01', name=member.name)
        member.save(update_fields=['employee'])
        StaffingApproval.objects.create(department=self.target, period=self.period, headcount=1, basis='调入名额')
        StaffingRoster.objects.create(department=self.target, period=self.period, as_of=self.period.month,
            source='花名册', people_initialized=True)
        payload = dict(action='update', period=self.period.pk, member=member.pk, version=0,
            change_kind='transfer', reason='调整岗位配置', effective_on='2026-11-12',
            department=self.target.pk, name=member.name, position='销售支持', business_level='L4')
        self.assertEqual(self.client.post(self.url, payload).status_code, 200)
        member.refresh_from_db()
        old_roster.refresh_from_db()
        self.assertEqual(member.roster.department, self.target)
        self.assertEqual(member.business_level, 'L4')
        self.assertEqual(old_roster.positions, {})
        self.assertEqual(member.roster.positions, {'销售支持': 1})
        self.assertEqual(self.client.post(self.url, payload).status_code, 409)
        self.assertEqual(model.objects.count(), 1)

    def test_names_are_scoped_to_authorized_team_and_selected_month(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        url = f'/headcount/planning/?team={self.department.team_id}&month=2026-11'
        self.assertIn('测试业务员', str(self.client.get(url).context['staffing_dashboard']))
        viewer = get_user_model().objects.create_user('unscoped-people')
        self.client.force_login(viewer)
        self.assertNotIn('测试业务员', str(self.client.get(url).context['staffing_dashboard']))
        self.assertEqual(self.register(name='越权登记').status_code, 403)
        RevenueTeamAccess.objects.create(user=viewer, team=self.department.team)
        self.assertIn('测试业务员', str(self.client.get(url).context['staffing_dashboard']))
        Period.objects.create(month=date(2026, 10, 1))
        self.assertNotIn('测试业务员', str(self.client.get(url.replace('2026-11', '2026-10')).context['staffing_dashboard']))

    def test_closed_month_and_invalid_level_cannot_write(self):
        self.assertEqual(self.register(business_level='L9').status_code, 400)
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.register().status_code, 400)
        self.assertEqual(self.member_model().objects.count(), 0)

    def test_cross_team_move_requires_permission_for_both_sides(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        member = self.member_model().objects.get(pk=response.json()['id'])
        other = StaffingDepartment.objects.exclude(team=self.department.team).first()
        viewer = get_user_model().objects.create_user('team-people-manager')
        RevenueTeamAccess.objects.create(user=viewer, team=self.department.team)
        self.client.force_login(viewer)
        response = self.client.post(self.url, dict(action='update', period=self.period.pk,
            change_kind='transfer', reason='跨团队调动', effective_on='2026-11-12',
            member=member.pk, version=0, department=other.pk, name=member.name,
            position=member.position, business_level='L3'))
        self.assertEqual(response.status_code, 403)
        member.refresh_from_db()
        self.assertEqual(member.roster.department, self.department)

    def test_import_moves_levels_to_people_and_keeps_unassigned_people(self):
        self.member_model()
        from openpyxl import Workbook
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'source.xlsx'
            mapping = Path(directory) / 'groups.json'
            mapping.write_text(json.dumps({'已分组': '美洲业务组'}), encoding='utf-8')
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(['姓名', '一级组织', '部门', '岗位', '员工状态'])
            sheet.append(['已分组', '业务客户事业部', '卓优业务组L3', '业务员', '在职'])
            sheet.append(['未分组', '业务客户事业部', '求知业务组L0', '助理', '试用'])
            sheet.append(['待离职人员', '业务客户事业部', '卓优业务组L3', '业务员', '待离职'])
            workbook.save(path)
            StaffingDepartment.objects.create(team=self.department.team, name='卓优业务组L3', group='业务客户事业部')
            call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-12',
                         people=True, groups=str(mapping), commit=True, stdout=StringIO())
            model = self.member_model()
            self.assertEqual(model.objects.count(), 2)
            self.assertEqual(model.objects.get(name='已分组').business_level, 'L3')
            self.assertEqual(model.objects.get(name='已分组').roster.department, self.department)
            self.assertEqual(model.objects.get(name='未分组').roster.department.name, '业务客户待分组')
            self.assertFalse(StaffingDepartment.objects.get(name='卓优业务组L3').is_active)
            # A later import must not destroy manual registrations or moves.
            with self.assertRaises(CommandError):
                call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-12',
                             commit=True, stdout=StringIO())
            self.assertEqual(model.objects.count(), 2)

    def test_aggregate_snapshot_is_not_silently_replaced_by_one_manual_person(self):
        StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=date(2026, 11, 12), source='已有快照', positions={'业务员': 5})
        self.assertEqual(self.register().status_code, 400)
        self.assertEqual(StaffingRoster.objects.get(department=self.department).positions, {'业务员': 5})

    def test_retired_classification_remains_visible_in_its_historical_month(self):
        historical = Period.objects.create(month=date(2026, 10, 1), closed=True)
        department = StaffingDepartment.objects.create(team=self.department.team, name='旧分类L3',
            group='业务客户事业部', is_active=False)
        StaffingRoster.objects.create(department=department, period=historical,
            as_of=date(2026, 10, 31), source='历史快照', positions={'业务员': 1})
        response = self.client.get(f'/headcount/planning/?team={department.team_id}&department={department.pk}&month=2026-10')
        self.assertEqual(response.status_code, 200)
        row = next(row for row in response.context['staffing_dashboard']['departments'] if row['id'] == department.pk)
        self.assertEqual(row['actual'], 1)
        response = self.client.get(f'/headcount/planning/?team={department.team_id}&month=2026-11')
        self.assertNotIn(department.pk, [row['id'] for row in response.context['staffing_dashboard']['departments']])
