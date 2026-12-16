from datetime import date, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from workforce.models import Audit, Employee, Period, Plan, RevenueGoal, StaffingApproval, StaffingDepartment, StaffingMember, StaffingRoster


class StaffingMovementTests(TestCase):
    def setUp(self):
        clock = patch('django.utils.timezone.localdate', return_value=date(2026, 11, 20))
        clock.start()
        self.addCleanup(clock.stop)
        self.owner = get_user_model().objects.create_superuser('movement-owner', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.source = StaffingDepartment.objects.get(name='美洲业务组')
        self.target = StaffingDepartment.objects.get(name='欧洲业务组')
        for department in [self.source, self.target]:
            RevenueGoal.objects.create(unit=department.revenue_unit, period=self.period,
                value=1000000, per_capita_value=100000)
            StaffingApproval.objects.create(department=department, period=self.period, headcount=10, basis='测试核定')
        self.employee = Employee.objects.create(name='异动测试员')
        self.employee.set_identity_number('11010519491231002X')
        self.employee.save()
        self.roster = StaffingRoster.objects.create(department=self.source, period=self.period,
            as_of=date(2026, 11, 10), source='测试', first_organization='业务客户事业部',
            positions={'业务员': 1}, people_initialized=True)
        StaffingRoster.objects.create(department=self.target, period=self.period,
            as_of=date(2026, 11, 10), source='测试', first_organization='业务客户事业部',
            positions={}, people_initialized=True)
        self.member = StaffingMember.objects.create(roster=self.roster, employee=self.employee,
            name=self.employee.name, position='业务员', business_level='L2')
        self.member.set_identity_number('11010519491231002X')
        self.member.save()

    def adjust(self, **overrides):
        values = dict(action='update', period=self.period.pk, member=self.member.pk, version=0,
            department=self.source.pk, name=self.member.name, employee_number='', position='业务员',
            business_level='L2', change_kind='transfer', reason='岗位配置调整', effective_on='2026-11-12')
        return self.client.post('/headcount/people/', dict(values, **overrides))

    def rows(self, day=None):
        query = dict(division='业务客户事业部', month='2026-11')
        if day:
            query['date'] = day
        response = self.client.get('/headcount/planning/', query)
        self.assertEqual(response.status_code, 200)
        return {row['id']: row for row in response.context['staffing_dashboard']['departments']}

    def test_transfer_preserves_total_and_records_type_reason_and_effective_date(self):
        plans = list(Plan.objects.values())
        response = self.adjust(department=self.target.pk, position='销售支持', reason='支援欧洲业务')
        self.assertEqual(response.status_code, 200)
        before, after = self.rows('2026-11-11'), self.rows('2026-11-12')
        self.assertEqual((before[self.source.pk]['actual'], before[self.target.pk]['actual']), (1, 0))
        self.assertEqual((after[self.source.pk]['actual'], after[self.target.pk]['actual']), (0, 1))
        self.assertEqual(before[self.source.pk]['approved'] - before[self.source.pk]['actual'], 9)
        self.assertEqual(after[self.source.pk]['approved'] - after[self.source.pk]['actual'], 10)
        self.assertEqual(after[self.target.pk]['approved'] - after[self.target.pk]['actual'], 9)
        self.member.refresh_from_db()
        self.assertEqual(self.member.employee_id, self.employee.pk)
        audit = Audit.objects.get(action='调整编制人员')
        self.assertEqual(audit.detail.get('change_kind'), 'transfer')
        self.assertEqual(audit.detail.get('reason'), '支援欧洲业务')
        self.assertEqual(audit.detail['effective_on'], '2026-11-12')
        self.assertIn('人员异动', after[self.target.pk]['changes'][0]['summary'])
        self.assertIn('支援欧洲业务', after[self.target.pk]['changes'][0]['summary'])
        self.assertEqual(list(Plan.objects.values()), plans)

    def test_correction_is_distinct_from_movement_and_keeps_headcount(self):
        response = self.adjust(change_kind='correction', position='业务专员', reason='原岗位名称录入错误')
        self.assertEqual(response.status_code, 200)
        audit = Audit.objects.get(action='调整编制人员')
        self.assertEqual(audit.detail.get('change_kind'), 'correction')
        self.assertEqual(audit.detail.get('reason'), '原岗位名称录入错误')
        rows = self.rows('2026-11-12')
        self.assertEqual(rows[self.source.pk]['actual'], 1)
        self.assertEqual(rows[self.source.pk]['people'][0]['position'], '业务专员')
        self.assertIn('资料更正', rows[self.source.pk]['changes'][0]['summary'])

    def test_departure_releases_headcount_but_preserves_employee_and_history(self):
        response = self.adjust(change_kind='departure', reason='个人原因离职')
        self.assertEqual(response.status_code, 200)
        before, after = self.rows('2026-11-11'), self.rows('2026-11-12')
        self.assertEqual(before[self.source.pk]['actual'], 1)
        self.assertEqual(before[self.source.pk]['people'][0]['id'], self.member.pk)
        self.assertEqual(after[self.source.pk]['actual'], 0)
        self.assertEqual(after[self.source.pk]['approved'] - after[self.source.pk]['actual'], 10)
        self.assertEqual(after[self.source.pk]['people'], [])
        current = self.rows()
        self.assertEqual(current[self.source.pk]['actual'], 0)
        self.assertEqual(current[self.source.pk]['people'], [])
        self.member.refresh_from_db()
        self.assertEqual(self.member.left_on, date(2026, 11, 12))
        self.assertEqual(self.member.employee_id, self.employee.pk)
        self.assertEqual(self.member.roster_id, self.roster.pk)
        self.assertEqual(StaffingMember.objects.count(), 1)
        self.assertTrue(Employee.objects.filter(pk=self.employee.pk).exists())
        audit = Audit.objects.get(action='调整编制人员')
        self.assertIsNone(audit.detail['before']['left_on'])
        self.assertEqual(audit.detail['after']['left_on'], '2026-11-12')
        self.assertIn('离职', after[self.source.pk]['changes'][0]['summary'])
        self.assertIn('个人原因离职', after[self.source.pk]['changes'][0]['summary'])

    def test_updates_require_kind_reason_and_explicit_date_without_writing(self):
        for overrides in [dict(change_kind=''), dict(change_kind='unknown'), dict(reason='  '),
                          dict(effective_on=''), dict(reason='长' * 1001)]:
            with self.subTest(overrides=overrides):
                response = self.adjust(department=self.target.pk, **overrides)
                self.assertEqual(response.status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.version, 0)
        self.assertFalse(Audit.objects.filter(action='调整编制人员').exists())

    def test_departure_cannot_also_change_department_or_position(self):
        for overrides in [dict(department=self.target.pk), dict(position='销售支持')]:
            response = self.adjust(change_kind='departure', **overrides)
            self.assertEqual(response.status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.version, 0)

    def test_departed_person_cannot_be_moved_or_depart_again(self):
        self.assertEqual(self.adjust(change_kind='departure').status_code, 200)
        self.assertEqual(self.adjust(change_kind='departure', version=0).status_code, 409)
        for kind in ['departure', 'transfer', 'correction']:
            response = self.adjust(change_kind=kind, version=1, department=self.target.pk)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(Audit.objects.filter(action='调整编制人员').count(), 1)

    def test_movement_must_change_assignment_and_cannot_change_identity_details(self):
        for overrides in [dict(), dict(employee_number='换工号'), dict(name='换人')]:
            response = self.adjust(**overrides)
            self.assertEqual(response.status_code, 400)

    def test_closed_month_and_backdated_departure_do_not_write(self):
        self.assertEqual(self.adjust(change_kind='departure', effective_on='2026-11-09').status_code, 400)
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.adjust(change_kind='departure').status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.version, 0)

    def test_roster_updates_enforce_personnel_role_even_with_team_access(self):
        from django.contrib.auth.models import Permission
        from workforce.models import AccountApplication, RevenueTeamAccess
        finance = get_user_model().objects.create_user('movement-finance')
        AccountApplication.objects.create(user=finance, requested_role='finance',
            approved_role='finance', status='approved')
        finance.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        RevenueTeamAccess.objects.create(user=finance, team=self.source.team)
        self.client.force_login(finance)
        for values in [dict(department=self.target.pk), dict(change_kind='departure'),
                       dict(change_kind='correction', position='业务专员')]:
            with self.subTest(values=values):
                self.assertEqual(self.adjust(**values).status_code, 403)
        self.member.refresh_from_db()
        self.assertEqual((self.member.version, self.member.roster_id), (0, self.roster.pk))
        self.assertFalse(Audit.objects.filter(action='调整编制人员').exists())

    def test_roster_movement_requires_linked_employee(self):
        self.member.employee = None
        self.member.save()
        for values in [dict(department=self.target.pk), dict(change_kind='departure')]:
            with self.subTest(values=values):
                response = self.adjust(**values)
                self.assertEqual(response.status_code, 400)
                self.assertIn('关联员工档案', response.json()['error'])
        self.member.refresh_from_db()
        self.assertEqual(self.member.version, 0)

    def test_roster_transfer_and_correction_cannot_bypass_zero_group_quota(self):
        StaffingApproval.objects.filter(department=self.target).update(headcount=0)
        for kind in ['transfer', 'correction']:
            with self.subTest(kind=kind):
                response = self.adjust(department=self.target.pk, change_kind=kind)
                self.assertEqual(response.status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.roster_id, self.roster.pk)
        self.assertFalse(Audit.objects.filter(action='调整编制人员').exists())

    def test_roster_transfer_respects_waiting_seat(self):
        from workforce.models import RecruitmentHold, StaffingRequest
        StaffingApproval.objects.filter(department=self.target).update(headcount=1)
        application = StaffingRequest.objects.create(department=self.target, period=self.period,
            kind='recruitment', position='业务员', count=1, reason='补缺', status='approved', created_by=self.owner)
        hold = RecruitmentHold.objects.create(application=application, created_by=self.owner)
        RecruitmentHold.objects.filter(pk=hold.pk).update(
            created_at=timezone.make_aware(datetime(2026, 11, 12, 12)))
        self.assertEqual(self.adjust(department=self.target.pk).status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.roster_id, self.roster.pk)

    def test_roster_position_change_checks_quota_inside_same_group(self):
        StaffingApproval.objects.filter(department=self.source).update(position_headcounts={'业务员': 10})
        for kind in ['transfer', 'correction']:
            with self.subTest(kind=kind):
                self.assertEqual(self.adjust(position='未核定岗位', change_kind=kind).status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.position, '业务员')
