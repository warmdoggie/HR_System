from datetime import date, datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.utils import timezone

from workforce.models import (AccountApplication, Audit, Organization, Period, Plan, RevenueTeamAccess, StaffingApproval,
                              StaffingDepartment, StaffingMember, StaffingRequest, StaffingRoster)


class HiringWorkflowTests(TestCase):
    def setUp(self):
        self.enterContext(patch('django.utils.timezone.now',
                                return_value=timezone.make_aware(datetime(2026, 11, 20, 12))))
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.applicant = self.user('HR经办', 'hr')
        self.reviewer = self.user('指定HRBP', 'hrbp')
        self.other = self.user('另一HRBP', 'hrbp')
        self.approval = StaffingApproval.objects.create(department=self.department, period=self.period,
            headcount=3, basis='核定')
        roster = StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=date(2026, 11, 1), source='测试', positions={'业务员': 1}, people_initialized=True)
        StaffingMember.objects.create(roster=roster, name='原人员', position='业务员')
        self.client.force_login(self.applicant)

    def user(self, name, role, team=True):
        user = get_user_model().objects.create_user(name)
        AccountApplication.objects.create(user=user, requested_role=role, approved_role=role, status='approved')
        user.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        if team:
            RevenueTeamAccess.objects.create(user=user, team=self.department.team)
        return user

    def submit(self, **overrides):
        """Seed a historical request to verify existing approvals survive the split."""
        values = dict(department=self.department, period=self.period, created_by=self.applicant,
            kind='recruitment', position='业务员', count=1, reason='补充人员', approver=self.reviewer,
            job_description='客户开发及订单跟进')
        return StaffingRequest.objects.create(**(values | overrides))

    def test_inbox_distinguishes_no_work_from_no_matches(self):
        self.client.force_login(self.reviewer)
        empty = self.client.get('/hiring/?view=inbox')
        self.assertNotContains(empty, 'class="hiring-requests"')
        self.assertNotContains(empty, 'role="search"')
        self.assertContains(empty, '暂无待审批申请')

        self.submit()
        filtered = self.client.get('/hiring/?view=inbox&q=设计')
        self.assertContains(filtered, 'role="search"')
        self.assertContains(filtered, '清除搜索')
        self.assertNotContains(filtered, '暂无待审批申请')
        inbox = self.client.get('/hiring/?view=inbox')
        self.assertContains(inbox, '业务员')
        self.assertContains(inbox, '查看并审批')
        self.assertNotContains(inbox, '暂无待审批申请')

    def test_named_reviewer_receives_inbox_and_other_reviewer_cannot_decide(self):
        application = self.submit()
        self.assertEqual(application.approver_id, self.reviewer.pk)
        self.client.force_login(self.reviewer)
        inbox = self.client.get('/hiring/?month=2026-11&view=inbox')
        self.assertIn(application.pk, [a.pk for a in inbox.context['applications']])
        self.client.force_login(self.other)
        inbox = self.client.get('/hiring/?month=2026-11&view=inbox')
        self.assertNotIn(application.pk, [a.pk for a in inbox.context['applications']])
        self.assertEqual(self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='越权同意')).status_code, 403)
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='同意')).status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.reviewed_by_id, self.reviewer.pk)

    def test_self_missing_and_out_of_scope_approvers_are_rejected(self):
        outside = self.user('其他团队审批人', 'hrbp', team=False)
        base = dict(action='create', department=self.department.pk, period=self.period.pk,
            kind='recruitment', position='业务员', count=1, reason='补充人员')
        for approver in ['', str(self.applicant.pk), str(outside.pk)]:
            self.assertEqual(self.client.post('/hiring/?month=2026-11', dict(base, approver=approver)).status_code, 400)
        self.assertEqual(StaffingRequest.objects.count(), 0)

    def test_approver_directory_returns_names_roles_and_only_authorized_people(self):
        outside = self.user('不应被列出', 'hrbp', team=False)
        response = self.client.get(f'/hiring/approvers/?department={self.department.pk}')
        self.assertEqual(response.status_code, 200)
        candidates = response.json()['approvers']
        self.assertIn(dict(id=self.reviewer.pk, name='指定HRBP', role='hrbp', role_label='HRBP'), candidates)
        self.assertNotIn(outside.pk, [row['id'] for row in candidates])
        self.assertNotIn(self.applicant.pk, [row['id'] for row in candidates])
        self.client.force_login(outside)
        self.assertEqual(self.client.get(f'/hiring/approvers/?department={self.department.pk}').status_code, 403)

    def test_scope_revocation_blocks_previously_assigned_reviewer(self):
        application = self.submit()
        RevenueTeamAccess.objects.filter(user=self.reviewer).delete()
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='失去范围后审批')).status_code, 403)

    def test_overview_is_chart_led_and_form_is_not_always_displayed(self):
        response = self.client.get('/hiring/?month=2026-11')
        self.assertContains(response, '待我审批')
        self.assertContains(response, '我的申请')
        self.assertContains(response, 'data-hiring-charts')
        self.assertNotContains(response, 'hiring-columns')

    def test_increase_approval_updates_real_group_and_position_quotas_once(self):
        application = self.submit(kind='increase', count=2)
        self.client.force_login(self.reviewer)
        values = dict(action='approve', request=application.pk, review_reason='新增业务量确认', position_before=1)
        self.assertEqual(self.client.post('/hiring/', values).status_code, 302)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 5)
        self.assertEqual(self.approval.position_headcounts, {'业务员': 3})
        application.refresh_from_db()
        self.assertEqual(application.headcount_effect['position_after'], 3)
        self.assertEqual(self.client.post('/hiring/', values).status_code, 400)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 5)
        page = self.client.get(f'/headcount/planning/?month=2026-11&department={self.department.pk}')
        row = next(r for r in page.context['staffing_dashboard']['departments'] if r['id'] == self.department.pk)
        self.assertEqual(row['approved'], 5)
        self.assertEqual(next(job for job in row['jobs'] if job['name'] == '业务员')['approved'], 3)

    def test_increase_needs_confirmed_position_baseline_and_rejection_changes_nothing(self):
        application = self.submit(kind='increase')
        self.client.force_login(self.reviewer)
        values = dict(action='approve', request=application.pk, review_reason='同意')
        self.assertEqual(self.client.post('/hiring/', values).status_code, 400)
        self.assertEqual(self.client.post('/hiring/', dict(values, position_before=4)).status_code, 400)
        self.assertEqual(self.client.post('/hiring/', dict(values, action='reject')).status_code, 302)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)

    def test_backfill_approval_does_not_inflate_approved_quota(self):
        application = self.submit()
        self.client.force_login(self.reviewer)
        self.client.post('/hiring/', dict(action='approve', request=application.pk, review_reason='同意补缺'))
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)

    def test_position_update_preserves_other_existing_position_chart_values(self):
        organization = Organization.objects.create(code='hiring-chart', name='岗位来源组织')
        unit = self.department.revenue_unit
        unit.organization = organization
        unit.save()
        Plan.objects.create(organization=organization, period=self.period, position='设计师',
            grade='P1', headcount=2, approved=True, basis='已有核定')
        self.approval.position_headcounts = {'业务员': 1}
        self.approval.save()
        self.client.force_login(get_user_model().objects.create_superuser('图表复核员', password=None))
        page = self.client.get(f'/headcount/planning/?month=2026-11&department={self.department.pk}')
        row = next(r for r in page.context['staffing_dashboard']['departments'] if r['id'] == self.department.pk)
        self.assertEqual({job['name']: job['approved'] for job in row['jobs']}, {'业务员': 1, '设计师': 2})

    def test_failed_increase_rolls_back_quota_and_approval(self):
        application = self.submit(kind='increase')
        StaffingMember.objects.filter(roster__department=self.department, roster__period=self.period).delete()
        StaffingRoster.objects.filter(department=self.department, period=self.period).delete()
        self.client.force_login(self.reviewer)
        response = self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='缺少人数核对', position_before=1))
        self.assertEqual(response.status_code, 400)
        self.approval.refresh_from_db()
        application.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)
        self.assertEqual(self.approval.position_headcounts, {})
        self.assertEqual(application.status, 'pending')
        self.assertEqual(application.headcount_effect, {})

    def test_position_quota_blocks_backfill_even_if_group_has_spare_seats(self):
        self.approval.position_headcounts = {'业务员': 1}
        self.approval.save()
        application = self.submit()
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='岗位已满')).status_code, 400)

    def test_reassignment_moves_inbox_and_removes_previous_reviewers_authority(self):
        application = self.submit()
        self.assertEqual(self.client.post('/hiring/', dict(action='assign', request=application.pk,
            approver=self.other.pk)).status_code, 302)
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='原审批人')).status_code, 403)
        self.client.force_login(self.other)
        self.assertContains(self.client.get('/hiring/?month=2026-11&view=inbox'), '业务员')
        self.assertEqual(self.client.post('/hiring/', dict(action='approve', request=application.pk,
            review_reason='新指定审批人')).status_code, 302)

    def test_existing_unassigned_application_renders_and_can_be_routed(self):
        application = StaffingRequest.objects.create(kind='recruitment', department=self.department,
            period=self.period, position='历史岗位', count=1, reason='原有待审核', created_by=self.applicant)
        self.assertContains(self.client.get('/hiring/?month=2026-11'), '待指定')
        self.assertContains(self.client.get(f'/hiring/?month=2026-11&request={application.pk}'), '指定审批人')
        self.assertEqual(self.client.post('/hiring/', dict(action='assign', request=application.pk,
            approver=self.reviewer.pk)).status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.approver_id, self.reviewer.pk)

    def test_retained_audit_without_actor_still_renders_in_detail(self):
        application = self.submit()
        Audit.objects.create(user=None, action='招聘需求处理', detail={'request_id': application.pk})
        self.assertContains(self.client.get(f'/hiring/?request={application.pk}'), '已删除账号')
