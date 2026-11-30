from datetime import UTC, date, datetime
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase

from workforce.models import (AccountApplication, Audit, Period, RevenueTeamAccess, StaffingApproval,
                              StaffingDepartment, StaffingMember, StaffingRequest, StaffingRoster)


class HiringTests(TestCase):
    def setUp(self):
        clock = patch('django.utils.timezone.localdate', return_value=date(2026, 11, 20))
        clock.start()
        self.addCleanup(clock.stop)
        instant = patch('django.utils.timezone.now', return_value=datetime(2026, 11, 18, 2, tzinfo=UTC))
        instant.start()
        self.addCleanup(instant.stop)
        self.owner = get_user_model().objects.create_superuser('招聘审核员', password=None)
        self.client.force_login(self.owner)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.applicant = get_user_model().objects.create_user('招聘申请经办人')
        RevenueTeamAccess.objects.create(user=self.applicant, team=self.department.team)
        self.approval = StaffingApproval.objects.create(department=self.department, period=self.period,
            headcount=3, basis='年度核定')
        self.roster = StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=date(2026, 11, 10), source='花名册', positions={'业务员': 1}, people_initialized=True)
        StaffingMember.objects.create(roster=self.roster, name='已有人员', position='业务员')

    def create_request(self, **overrides):
        """Existing pending requests must remain executable after the workflow change."""
        values = dict(department_id=self.department.pk, period_id=self.period.pk,
            position='业务员', count=2, reason='补充团队缺口', kind='recruitment', approver_id=self.owner.pk,
            job_description='客户开发及订单跟进', created_by=self.applicant)
        application = StaffingRequest.objects.create(**(values | overrides))
        self.client.force_login(self.owner)
        return application

    def act(self, application, action, **values):
        return self.client.post('/hiring/?month=2026-11', dict(request=application.pk, action=action, **values))

    def register_waiting(self, application, name):
        response = self.act(application, 'wait', name=name, expected_on='2026-11-25')
        self.assertEqual(response.status_code, 302, response.content[:200])
        return application.holds.latest('pk').pk

    def test_empty_workspace_and_capacity_use_current_staffing_records(self):
        response = self.client.get('/hiring/?month=2026-11')
        self.assertEqual(response.status_code, 200)
        row = next(row for row in response.context['capacity_rows'] if row['department'].pk == self.department.pk)
        self.assertEqual((row['approved'], row['actual'], row['reserved'], row['available']), (3, 1, 0, 2))
        self.assertContains(response, '尚无招聘需求')
        self.assertContains(response, '义乌 toB / 业务客户事业部 / 美洲业务组')
        self.assertEqual(StaffingRequest.objects.count(), 0)

    def test_approval_reserves_and_partial_arrival_updates_original_roster_once(self):
        application = self.create_request()
        self.assertEqual(application.status, 'pending')
        self.assertEqual(self.act(application, 'approve', review_reason='同意补缺').status_code, 302)
        first_hold = self.register_waiting(application, '新到岗人员')
        second_hold = self.register_waiting(application, '另一到岗人员')
        home = self.client.get('/?month=2026-11').context['operations']
        self.assertEqual((home['staffing']['people'], home['staffing']['reserved'], home['hiring']['arrivals']), (1, 2, 0))
        self.assertEqual(self.act(application, 'arrive', hold=first_hold, name='新到岗人员', effective_on='2026-11-18').status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, 'approved')
        arrival = apps.get_model('workforce', 'RecruitmentArrival').objects.get(application=application)
        self.assertEqual(arrival.member.roster_id, self.roster.pk)
        self.assertEqual(arrival.member.position, '业务员')
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.positions, {'业务员': 2})
        page = self.client.get('/hiring/?month=2026-11')
        row = next(row for row in page.context['capacity_rows'] if row['department'].pk == self.department.pk)
        self.assertEqual((row['actual'], row['reserved'], row['available']), (2, 1, 0))
        home = self.client.get('/?month=2026-11').context['operations']
        self.assertEqual((home['staffing']['people'], home['staffing']['reserved'], home['hiring']['arrivals']), (2, 1, 1))
        self.assertEqual(home['hiring']['arrival'], page.context['hiring_charts']['arrival'])
        original = self.client.get(f'/headcount/planning/?month=2026-11&department={self.department.pk}')
        original_row = next(row for row in original.context['staffing_dashboard']['departments']
                            if row['id'] == self.department.pk)
        self.assertEqual(original_row['actual'], 2)
        self.assertEqual(self.act(application, 'arrive', hold=first_hold, name='新到岗人员', effective_on='2026-11-18').status_code, 400)
        self.assertEqual(StaffingMember.objects.filter(name='新到岗人员').count(), 1)
        self.assertEqual(self.act(application, 'arrive', hold=second_hold, name='另一到岗人员', effective_on='2026-11-19').status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, 'completed')
        self.assertEqual(self.act(application, 'arrive', name='越额人员', effective_on='2026-11-20').status_code, 400)
        self.assertTrue(Audit.objects.filter(action='招聘到岗登记').exists())

    def test_repeated_and_competing_approvals_cannot_reserve_twice(self):
        first, second = self.create_request(), self.create_request()
        self.assertEqual(self.act(first, 'approve', review_reason='同意').status_code, 302)
        self.assertEqual(self.act(first, 'approve', review_reason='重复').status_code, 400)
        self.assertEqual(self.act(second, 'approve', review_reason='同意开展招聘').status_code, 302)
        self.register_waiting(first, '名额甲')
        self.register_waiting(first, '名额乙')
        self.assertEqual(self.act(second, 'wait', name='无空位', expected_on='2026-11-25').status_code, 400)
        second.refresh_from_db()
        self.assertEqual(second.status, 'approved')

    def test_missing_approval_or_unknown_roster_cannot_start_recruiting(self):
        application = self.create_request()
        self.approval.delete()
        self.assertEqual(self.act(application, 'approve', review_reason='无编制').status_code, 400)
        self.approval.pk = None
        self.approval.save()
        StaffingMember.objects.all().delete()
        self.roster.delete()
        self.assertEqual(self.act(application, 'approve', review_reason='人数待核对').status_code, 400)

    def test_pending_arrival_and_lowered_capacity_are_blocked(self):
        application = self.create_request()
        self.assertEqual(self.act(application, 'arrive', name='未审核人员', effective_on='2026-11-18').status_code, 400)
        self.act(application, 'approve', review_reason='同意')
        hold = self.register_waiting(application, '超额人员')
        self.approval.headcount = 1
        self.approval.save()
        self.assertEqual(self.act(application, 'arrive', hold=hold, name='超额人员', effective_on='2026-11-18').status_code, 400)
        self.assertFalse(StaffingMember.objects.filter(name='超额人员').exists())

    def test_cancel_releases_only_remaining_seats_and_keeps_arrivals(self):
        application = self.create_request()
        self.act(application, 'approve', review_reason='同意')
        hold = self.register_waiting(application, '已到岗')
        self.register_waiting(application, '未到岗')
        self.act(application, 'arrive', hold=hold, name='已到岗', effective_on='2026-11-18')
        self.assertEqual(self.act(application, 'cancel', review_reason='剩余名额取消').status_code, 302)
        self.assertTrue(StaffingMember.objects.filter(name='已到岗').exists())
        row = next(row for row in self.client.get('/hiring/?month=2026-11').context['capacity_rows']
                   if row['department'].pk == self.department.pk)
        self.assertEqual((row['reserved'], row['available']), (0, 1))

    def test_scope_read_and_write_and_review_permissions(self):
        application = self.create_request()
        user = get_user_model().objects.create_user('团队招聘登记员')
        RevenueTeamAccess.objects.create(user=user, team=self.department.team)
        self.client.force_login(user)
        self.assertEqual(self.act(application, 'approve', review_reason='无审核权').status_code, 403)
        self.assertEqual(self.client.get('/hiring/?month=2026-11').status_code, 200)
        outsider = get_user_model().objects.create_user('无范围人员')
        self.client.force_login(outsider)
        self.assertNotContains(self.client.get('/hiring/?month=2026-11'), '补充团队缺口')
        self.assertEqual(self.act(application, 'arrive', name='越权', effective_on='2026-11-18').status_code, 403)
        self.assertEqual(self.client.get(f'/hiring/?request={application.pk}&month=2026-11').status_code, 403)

    def test_closed_month_and_get_and_csrf_cannot_mutate(self):
        application = self.create_request()
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.act(application, 'approve', review_reason='关账').status_code, 400)
        self.client.get(f'/hiring/?request={application.pk}&action=approve&month=2026-11')
        application.refresh_from_db()
        self.assertEqual(application.status, 'pending')
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.post('/hiring/', dict(action='approve', request=application.pk)).status_code, 403)

    def test_progress_and_date_validation(self):
        application = self.create_request()
        self.act(application, 'approve', review_reason='同意')
        hold = self.register_waiting(application, '日期无效')
        self.assertEqual(self.act(application, 'progress', stage='offer').status_code, 400)
        for day in ['2026-12-01', '2026-11-25', '2026-11-01']:
            self.assertEqual(self.act(application, 'arrive', hold=hold, name='日期无效', effective_on=day).status_code, 400)
        self.assertFalse(StaffingMember.objects.filter(name='日期无效').exists())

    def test_bad_request_id_and_unknown_actions_do_not_create_records(self):
        self.assertEqual(self.client.get('/hiring/?request=bad').status_code, 400)
        self.assertEqual(self.client.post('/hiring/', {'action': 'approve'}).status_code, 400)
        self.assertEqual(self.client.get('/hiring/?month=2026-10').status_code, 200)
        self.assertEqual(StaffingRequest.objects.count(), 0)

    def test_demo_headcount_does_not_authorize_hiring_and_rejection_is_terminal(self):
        application = self.create_request()
        self.approval.is_demo = True
        self.approval.save()
        self.assertEqual(self.act(application, 'approve', review_reason='模拟名额').status_code, 400)
        self.assertEqual(self.act(application, 'reject', review_reason='退回核对').status_code, 302)
        self.assertEqual(self.act(application, 'approve', review_reason='重复审核').status_code, 400)

    def test_authorized_team_can_record_arrivals_after_admin_approval(self):
        application = self.create_request()
        self.act(application, 'approve', review_reason='管理员审核')
        member = get_user_model().objects.create_user('招聘经办人')
        AccountApplication.objects.create(user=member, requested_role='recruitment', approved_role='recruitment', status='approved')
        member.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        RevenueTeamAccess.objects.create(user=member, team=self.department.team)
        self.client.force_login(member)
        hold = self.register_waiting(application, '团队到岗人员')
        self.assertEqual(self.act(application, 'arrive', hold=hold, name='团队到岗人员', effective_on='2026-11-18').status_code, 302)
        self.assertTrue(StaffingMember.objects.filter(name='团队到岗人员').exists())

    def test_same_name_arrival_can_use_identity_and_creates_dated_snapshot(self):
        person = StaffingMember.objects.get(name='已有人员')
        person.set_identity_number('11010519491231002X')
        person.save()
        application = self.create_request(count=1)
        self.act(application, 'approve', review_reason='同名员工已核对')
        hold = self.register_waiting(application, '已有人员')
        self.assertEqual(self.act(application, 'arrive', hold=hold, name='已有人员', identity_number='440524188001010014',
            effective_on='2026-11-18').status_code, 302)
        self.assertEqual(StaffingMember.objects.filter(name='已有人员').count(), 2)
        snapshot = self.roster.days.get(day=date(2026, 11, 18))
        self.assertEqual(snapshot.positions['业务员'], 2)
        self.assertNotIn('440524188001010014', str(snapshot.people))


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class HiringConcurrencyTests(TransactionTestCase):
    def setUp(self):
        clock = patch('django.utils.timezone.localdate', return_value=date(2026, 11, 20))
        clock.start()
        self.addCleanup(clock.stop)

    def test_recruitment_and_reduction_cannot_both_use_the_same_vacancy(self):
        from workforce.hiring import process
        owner = get_user_model().objects.create_superuser('增减并发审核人', password=None)
        applicant = get_user_model().objects.create_user('增减并发申请人')
        period = Period.objects.create(month=date(2026, 11, 1))
        department = StaffingDepartment.objects.create(name='增减并发组')
        approval = StaffingApproval.objects.create(department=department, period=period, headcount=1,
            position_headcounts={'业务员': 1}, basis='一名空缺')
        StaffingRoster.objects.create(department=department, period=period, as_of=period.month,
            source='已核对无人', positions={}, people_initialized=True)
        applications = [StaffingRequest.objects.create(kind=kind, department=department,
            period=period, position='业务员', count=1, reason='并发需求', created_by=applicant,
            approver=owner) for kind in ['recruitment', 'decrease']]
        process(owner, applications[0].pk, 'approve', {'review_reason': '招聘获批'})
        barrier = Barrier(2)

        def approve(application):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                if application.kind == 'recruitment':
                    process(owner, application.pk, 'wait', {'name': '并发候选人', 'expected_on': '2026-11-25'})
                else:
                    process(owner, application.pk, 'approve', {'review_reason': '同意'})
                return 'accepted'
            except ValidationError:
                return 'blocked'
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(list(executor.map(approve, applications)), ['accepted', 'blocked'])
        approval.refresh_from_db()
        self.assertIn(approval.headcount, [0, 1])
        self.assertEqual(apps.get_model('workforce', 'RecruitmentHold').objects.filter(status='waiting').count(), approval.headcount)

    def test_simultaneous_increases_add_both_group_and_position_quotas(self):
        from workforce.hiring import process
        owner = get_user_model().objects.create_superuser('并发增编审批人', password=None)
        applicant = get_user_model().objects.create_user('并发增编申请人')
        period = Period.objects.create(month=date(2026, 11, 1))
        department = StaffingDepartment.objects.create(name='并发增编业务组')
        approval = StaffingApproval.objects.create(department=department, period=period, headcount=1,
            position_headcounts={'业务员': 1}, basis='原核定')
        StaffingRoster.objects.create(department=department, period=period, as_of=period.month,
            source='测试', positions={}, people_initialized=True)
        applications = [StaffingRequest.objects.create(kind='increase', department=department,
            period=period, position='业务员', count=1, reason='新增业务', created_by=applicant,
            approver=owner) for _ in range(2)]
        barrier = Barrier(2)

        def approve(application):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                process(owner, application.pk, 'approve', {'review_reason': '同意新增'})
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(approve, applications))
        approval.refresh_from_db()
        self.assertEqual(approval.headcount, 3)
        self.assertEqual(approval.position_headcounts, {'业务员': 3})
        self.assertEqual(StaffingRequest.objects.filter(status='approved').count(), 2)

    def test_two_simultaneous_waiting_registrations_cannot_claim_the_same_last_seat(self):
        from workforce.hiring import process
        owner = get_user_model().objects.create_superuser('并发审核员', password=None)
        applicant = get_user_model().objects.create_user('并发申请人')
        period = Period.objects.create(month=date(2026, 11, 1))
        department = StaffingDepartment.objects.create(name='并发业务组')
        StaffingApproval.objects.create(department=department, period=period, headcount=1, basis='最后一名')
        StaffingRoster.objects.create(department=department, period=period, as_of=date(2026, 11, 1),
            source='测试', positions={}, people_initialized=True)
        applications = [StaffingRequest.objects.create(kind='recruitment', department=department,
            period=period, position='业务员', count=1, reason='并发测试', created_by=applicant,
            approver=owner) for _ in range(2)]
        for application in applications:
            process(owner, application.pk, 'approve', {'review_reason': '招聘获批'})
        barrier = Barrier(2)

        def approve(application):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                process(owner, application.pk, 'wait', {'name': f'候选人{application.pk}', 'expected_on': '2026-11-25'})
                return 'approved'
            except ValidationError:
                return 'blocked'
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(approve, applications))
        self.assertCountEqual(results, ['approved', 'blocked'])
        self.assertEqual(apps.get_model('workforce', 'RecruitmentHold').objects.filter(status='waiting').count(), 1)
