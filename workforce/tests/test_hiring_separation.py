from datetime import UTC, date, datetime
from unittest.mock import patch

from django.test import TestCase

from workforce.models import Employee, StaffingRequest
from . import test_hiring_workflow


class HiringSeparationTests(TestCase):
    user = test_hiring_workflow.HiringWorkflowTests.user

    def setUp(self):
        test_hiring_workflow.HiringWorkflowTests.setUp(self)
        clock = patch('django.utils.timezone.localdate', return_value=date(2026, 11, 21))
        clock.start()
        self.addCleanup(clock.stop)
        instant = patch('django.utils.timezone.now', return_value=datetime(2026, 11, 21, 2, tzinfo=UTC))
        instant.start()
        self.addCleanup(instant.stop)
        self.approval.position_headcounts = {'业务员': 3}
        self.approval.save()

    def submit(self, **overrides):
        return self.client.post('/hiring/?month=2026-11', dict(action='create',
            kind='recruitment', department=self.department.pk, period=self.period.pk,
            position='业务员', count=1, reason='补缺', job_description='客户开发与订单跟进', **overrides))

    def act(self, application, action, **values):
        return self.client.post('/hiring/', dict(request=application.pk, action=action, **values))

    def test_materials_go_to_hr_without_approver_or_quota_change(self):
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        self.assertEqual(application.status, 'ready')
        self.assertIsNone(application.approver_id)
        self.assertIsNone(application.reviewed_at)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)
        self.assertEqual(application.holds.count(), 0)
        self.assertEqual(self.act(application, 'start').status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, 'approved')
        self.assertIsNone(application.reviewed_at)
        self.assertEqual(self.act(application, 'start').status_code, 400)

    def test_non_hr_cannot_start_or_register_waiting_even_with_team_access(self):
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        finance = self.user('财务提交人', 'finance')
        self.client.force_login(finance)
        self.assertEqual(self.act(application, 'start').status_code, 403)
        self.client.force_login(self.applicant)
        self.assertEqual(self.act(application, 'start').status_code, 302)
        self.client.force_login(finance)
        self.assertEqual(self.act(application, 'wait', name='候选人', expected_on='2026-11-25').status_code, 403)
        self.assertEqual(application.holds.count(), 0)

    def test_materials_require_jd_and_available_group_and_position_capacity(self):
        for change in [{'job_description': ''}, {'count': 3}, {'position': '未核定岗位'}]:
            values = dict(action='create', kind='recruitment', department=self.department.pk,
                period=self.period.pk, position='业务员', count=1, reason='补缺', job_description='客户开发')
            self.assertEqual(self.client.post('/hiring/', values | change).status_code, 400)
        self.assertFalse(StaffingRequest.objects.exists())

    def test_hr_start_rechecks_capacity_and_closed_month(self):
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        self.approval.position_headcounts = {'业务员': 1}
        self.approval.save()
        self.assertEqual(self.act(application, 'start').status_code, 400)
        self.approval.position_headcounts = {'业务员': 3}
        self.approval.save()
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.act(application, 'start').status_code, 400)
        application.refresh_from_db()
        self.assertEqual(application.status, 'ready')

    def test_group_only_quota_allows_materials_and_start_without_inventing_position_quota(self):
        self.approval.position_headcounts = {}
        self.approval.save()
        response = self.client.post('/hiring/', dict(action='create', kind='recruitment',
            department=self.department.pk, period=self.period.pk, position='测试岗位', count=1,
            reason='测试补缺', job_description='客户开发'))
        self.assertEqual(response.status_code, 302)
        application = StaffingRequest.objects.get()
        self.assertEqual(self.act(application, 'start').status_code, 302)
        self.approval.refresh_from_db()
        self.assertEqual((self.approval.headcount, self.approval.position_headcounts), (3, {}))

    def test_group_only_quota_still_blocks_excess_demand(self):
        self.approval.position_headcounts = {}
        self.approval.save()
        values = dict(action='create', kind='recruitment', department=self.department.pk,
            period=self.period.pk, position='测试岗位', count=3, reason='补缺', job_description='客户开发')
        response = self.client.post('/hiring/', values)
        self.assertEqual(response.status_code, 400)
        self.assertIn('可招聘名额不足', ' '.join(response.context['errors']))
        self.assertFalse(StaffingRequest.objects.exists())

    def test_wait_rechecks_position_quota_after_recruitment_started(self):
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        self.assertEqual(self.act(application, 'start').status_code, 302)
        self.approval.position_headcounts = {'其他岗位': 3}
        self.approval.save()
        response = self.act(application, 'wait', name='候选人', expected_on='2026-11-25')
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, '尚无核定名额', status_code=400)
        self.assertFalse(application.holds.exists())

    def test_arrival_rechecks_position_quota_but_release_remains_available(self):
        from workforce.models import StaffingMember
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        self.assertEqual(self.act(application, 'start').status_code, 302)
        self.assertEqual(self.act(application, 'wait', name='候选人', expected_on='2026-11-25').status_code, 302)
        hold = application.holds.get()
        self.approval.position_headcounts = {'其他岗位': 3}
        self.approval.save()
        response = self.act(application, 'arrive', hold=hold.pk, name=hold.name, effective_on='2026-11-21')
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, '尚无核定名额', status_code=400)
        hold.refresh_from_db()
        self.assertEqual(hold.status, 'waiting')
        self.assertFalse(application.arrivals.exists())
        self.assertEqual(StaffingMember.objects.count(), 1)
        self.assertEqual(self.act(application, 'release', hold=hold.pk, review_reason='岗位取消').status_code, 302)

    def test_missing_data_error_is_specific_and_visible_inside_materials_dialog(self):
        from html.parser import HTMLParser

        class DialogAlerts(HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_dialog = False
                self.has_alert = False

            def handle_starttag(self, tag, attrs):
                if tag == 'dialog':
                    self.in_dialog = True
                if self.in_dialog and dict(attrs).get('role') == 'alert':
                    self.has_alert = True

            def handle_endtag(self, tag):
                if tag == 'dialog':
                    self.in_dialog = False

        self.approval.delete()
        response = self.submit()
        self.assertEqual(response.status_code, 400)
        self.assertIn('业务组核定编制', ' '.join(response.context['errors']))
        self.assertNotIn('本月在岗人数', ' '.join(response.context['errors']))
        parser = DialogAlerts()
        parser.feed(response.content.decode())
        self.assertTrue(parser.has_alert)

    def test_increase_approval_only_changes_quota_then_requires_separate_materials(self):
        values = dict(action='create', kind='headcount_increase', department=self.department.pk,
            period=self.period.pk, position='业务员', count=2, reason='业务扩张', approver=self.reviewer.pk)
        self.assertEqual(self.client.post('/hiring/', values).status_code, 302)
        application = StaffingRequest.objects.get()
        self.assertEqual(application.status, 'pending')
        self.client.force_login(self.reviewer)
        self.assertEqual(self.act(application, 'approve', review_reason='同意').status_code, 302)
        application.refresh_from_db()
        self.approval.refresh_from_db()
        self.assertEqual((application.status, self.approval.headcount), ('completed', 5))
        self.assertEqual(self.approval.position_headcounts, {'业务员': 5})
        self.assertEqual(StaffingRequest.objects.count(), 1)
        self.assertEqual(self.act(application, 'wait', name='不得直接招聘', expected_on='2026-11-25').status_code, 400)
        page = self.client.get('/hiring/?month=2026-11')
        self.assertEqual(page.context['hiring_charts']['arrival']['total'], 0)
        self.assertEqual(self.submit().status_code, 302)
        self.assertEqual(StaffingRequest.objects.filter(kind='recruitment', status='ready').count(), 1)

    def test_adjustment_still_requires_other_authorized_reviewer(self):
        for approver in ['', self.applicant.pk]:
            response = self.client.post('/hiring/', dict(action='create', kind='headcount_increase',
                department=self.department.pk, period=self.period.pk, position='业务员', count=1,
                reason='扩编', approver=approver))
            self.assertEqual(response.status_code, 400)
        self.assertFalse(StaffingRequest.objects.exists())

    def test_increase_can_be_approved_before_recruitment_roster_is_ready(self):
        from workforce.models import StaffingMember, StaffingRoster
        self.assertEqual(self.client.post('/hiring/', dict(action='create', kind='headcount_increase',
            department=self.department.pk, period=self.period.pk, position='业务员', count=1,
            reason='批准下一阶段编制', approver=self.reviewer.pk)).status_code, 302)
        application = StaffingRequest.objects.get()
        StaffingMember.objects.all().delete()
        StaffingRoster.objects.all().delete()
        self.client.force_login(self.reviewer)
        self.assertEqual(self.act(application, 'approve', review_reason='同意增编').status_code, 302)
        application.refresh_from_db()
        self.approval.refresh_from_db()
        self.assertEqual((application.status, self.approval.headcount), ('completed', 4))
        self.assertEqual(self.submit().status_code, 400)

    def test_new_flow_wait_release_arrival_and_departure_preserve_quota(self):
        from workforce.staffing_people import save_member
        from workforce.hiring import capacity_rows
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        self.assertEqual(self.act(application, 'start').status_code, 302)
        self.assertEqual(self.act(application, 'wait', name='候选人甲', expected_on='2026-11-25').status_code, 302)
        hold = application.holds.get()
        self.assertEqual(self.act(application, 'release', hold=hold.pk, review_reason='放弃入职').status_code, 302)
        self.assertEqual(capacity_rows([self.department], self.period)[0]['reserved'], 0)
        self.assertEqual(self.act(application, 'wait', name='候选人乙', expected_on='2026-11-25').status_code, 302)
        hold = application.holds.get(status='waiting')
        self.assertEqual(self.act(application, 'arrive', hold=hold.pk, name='候选人乙', effective_on='2026-11-21').status_code, 302)
        row = capacity_rows([self.department], self.period)[0]
        self.assertEqual((row['approved'], row['actual'], row['reserved']), (3, 2, 0))
        member = application.arrivals.get().member
        member.employee = Employee.objects.create(number='ARRIVAL-01', name=member.name)
        member.save(update_fields=['employee'])
        save_member(self.applicant, dict(member=member.pk, version=member.version, department=self.department,
            period=self.period, name=member.name, employee_number='', position='业务员', business_level='',
            identity_number='', effective_on=date(2026, 11, 21), change_kind='departure', reason='离职'), update=True)
        row = capacity_rows([self.department], self.period)[0]
        self.assertEqual((row['approved'], row['actual'], row['reserved']), (3, 1, 0))

    def test_hr_can_cancel_another_submitters_ready_materials(self):
        self.assertEqual(self.submit().status_code, 302)
        application = StaffingRequest.objects.get()
        self.client.force_login(self.reviewer)
        self.assertEqual(self.act(application, 'cancel', review_reason='需求取消').status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.status, 'cancelled')

    def test_execution_and_adjustment_views_separate_records(self):
        self.assertEqual(self.submit().status_code, 302)
        recruitment = StaffingRequest.objects.get()
        adjustment = StaffingRequest.objects.create(kind='headcount_increase', department=self.department,
            period=self.period, position='业务员', count=1, reason='扩编', created_by=self.applicant,
            approver=self.reviewer)
        execution = self.client.get('/hiring/?month=2026-11&view=execution')
        adjustments = self.client.get('/hiring/?month=2026-11&view=adjustments')
        self.assertEqual([a.pk for a in execution.context['applications']], [recruitment.pk])
        self.assertEqual([a.pk for a in adjustments.context['applications']], [adjustment.pk])
        form = self.client.get('/hiring/?month=2026-11&new=1&kind=headcount_increase')
        self.assertEqual(set(dict(form.context['request_form'].fields['kind'].choices)),
                         {'headcount_increase', 'decrease'})
