from datetime import date, datetime, time
import csv
import io
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from workforce.models import (Audit, Employee, Period, RevenueTeamAccess, StaffingApproval, StaffingDepartment,
                              StaffingMember, StaffingRequest, StaffingRoster)
from workforce.staffing_people import save_member


class HiringContinuityTests(TestCase):
    def setUp(self):
        clock = patch('django.utils.timezone.localdate', return_value=date(2026, 11, 20))
        clock.start()
        self.addCleanup(clock.stop)
        self.enterContext(patch('django.utils.timezone.now',
            side_effect=lambda: timezone.make_aware(datetime.combine(timezone.localdate(), time(12)))))
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.applicant = get_user_model().objects.create_user('需求申请人')
        self.reviewer = get_user_model().objects.create_superuser('需求审批人', password=None)
        RevenueTeamAccess.objects.create(user=self.applicant, team=self.department.team)
        self.approval = StaffingApproval.objects.create(department=self.department, period=self.period,
            headcount=3, position_headcounts={'业务员': 3}, basis='年初规划确认')
        self.roster = StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=self.period.month, source='花名册', positions={'业务员': 2}, people_initialized=True)
        self.people = [StaffingMember.objects.create(roster=self.roster, name=name, position='业务员')
                       for name in ['原人员甲', '原人员乙']]

    def submit(self, **overrides):
        """Historical demands keep their original lifecycle across accounting months."""
        self.client.force_login(self.applicant)
        values = dict(department_id=self.department.pk, period_id=self.period.pk, created_by=self.applicant,
            position='业务员', count=1, reason='业务需求变化', kind='recruitment', approver_id=self.reviewer.pk,
            job_description='客户开发及订单跟进')
        if 'period' in overrides:
            overrides['period_id'] = overrides.pop('period')
        return StaffingRequest.objects.create(**(values | overrides))

    def act(self, application, action, **values):
        self.client.force_login(self.reviewer)
        return self.client.post('/hiring/', dict(request=application.pk, action=action,
            review_reason='同意业务调整', **values))

    def hold(self, application, name='跨月到岗人员'):
        self.assertEqual(self.act(application, 'wait', name=name, expected_on='2026-11-25').status_code, 302)
        return application.holds.latest('pk').pk

    def december(self):
        period = Period.objects.create(month=date(2026, 12, 1))
        roster = StaffingRoster.objects.create(department=self.department, period=period, as_of=period.month,
            source='12月花名册', positions={'业务员': 2}, people_initialized=True)
        for name in ['原人员甲', '原人员乙']:
            StaffingMember.objects.create(roster=roster, name=name, position='业务员')
        return period, roster

    def test_reduction_changes_quota_only_and_records_effect_date(self):
        application = self.submit(kind='decrease')
        self.assertEqual(self.act(application, 'approve').status_code, 302)
        self.approval.refresh_from_db()
        application.refresh_from_db()
        self.assertEqual((self.approval.headcount, self.approval.position_headcounts), (2, {'业务员': 2}))
        self.assertEqual(application.status, 'completed')
        self.assertEqual(application.headcount_effect['effective_on'], '2026-11-20')
        self.assertEqual((application.headcount_effect['department_before'], application.headcount_effect['department_after']), (3, 2))
        self.assertEqual(StaffingMember.objects.filter(roster=self.roster, left_on__isnull=True).count(), 2)
        self.assertEqual(self.act(application, 'approve').status_code, 400)
        self.assertEqual(self.act(application, 'arrive', name='减编不可到岗', effective_on='2026-11-20').status_code, 400)

    def test_cannot_reduce_occupied_seats_until_departure_and_departure_keeps_quota(self):
        application = self.submit(kind='decrease', count=2)
        self.assertEqual(self.act(application, 'approve').status_code, 400)
        person = self.people[0]
        person.employee = Employee.objects.create(number='DEPARTURE-01', name=person.name)
        person.save(update_fields=['employee'])
        save_member(self.reviewer, dict(member=person.pk, version=person.version, department=self.department,
            period=self.period, name=person.name, employee_number='', position='业务员', business_level='',
            identity_number='', effective_on=date(2026, 11, 19), change_kind='departure', reason='已确认离职'), update=True)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)
        self.assertEqual(self.act(application, 'approve').status_code, 302)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 1)
        self.assertEqual(StaffingRequest.objects.count(), 1)

    def test_reduction_cannot_take_a_seat_already_reserved_for_recruitment(self):
        recruitment = self.submit()
        self.assertEqual(self.act(recruitment, 'approve').status_code, 302)
        self.hold(recruitment)
        reduction = self.submit(kind='decrease')
        self.assertEqual(self.act(reduction, 'approve').status_code, 400)
        self.assertEqual(self.act(recruitment, 'cancel').status_code, 302)
        self.assertEqual(self.act(reduction, 'approve').status_code, 302)

    def test_original_request_and_quota_continue_into_next_month_without_another_approval(self):
        application = self.submit()
        self.act(application, 'approve')
        hold = self.hold(application)
        next_period, _ = self.december()
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            self.client.force_login(self.reviewer)
            page = self.client.get('/hiring/?month=2026-12')
            self.assertIn(application.pk, [a.pk for a in page.context['applications']])
            row = next(row for row in page.context['capacity_rows'] if row['department'].pk == self.department.pk)
            self.assertEqual((row['approved'], row['actual'], row['reserved'], row['available']), (3, 2, 1, 0))
            self.period.closed = True
            self.period.save()
            self.assertEqual(self.act(application, 'arrive', hold=hold, name='跨月到岗人员', effective_on='2026-12-10').status_code, 302)
        application.refresh_from_db()
        self.assertEqual((application.status, application.period_id), ('completed', self.period.pk))
        arrival = application.arrivals.get()
        self.assertEqual(arrival.member.roster.period_id, next_period.pk)
        self.assertEqual(StaffingRequest.objects.count(), 1)
        self.assertEqual(StaffingMember.objects.filter(roster=self.roster).count(), 2)

    def test_carry_over_reservation_blocks_another_recruitment(self):
        original = self.submit()
        self.act(original, 'approve')
        self.hold(original)
        next_period, _ = self.december()
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            duplicate = self.submit(period=next_period.pk)
            self.assertEqual(self.act(duplicate, 'approve').status_code, 400)
            self.assertEqual(self.act(original, 'cancel').status_code, 302)
            self.assertEqual(self.act(duplicate, 'approve').status_code, 302)

    def test_cross_month_arrival_checks_current_quota_and_current_month_close(self):
        application = self.submit()
        self.act(application, 'approve')
        hold = self.hold(application)
        next_period, _ = self.december()
        reduced = StaffingApproval.objects.create(department=self.department, period=next_period,
            headcount=2, position_headcounts={'业务员': 2}, basis='12月已调减')
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            self.assertEqual(self.act(application, 'arrive', hold=hold, name='跨月到岗人员', effective_on='2026-12-10').status_code, 400)
            reduced.headcount = 3
            reduced.position_headcounts = {'业务员': 3}
            reduced.save()
            next_period.closed = True
            next_period.save()
            self.assertEqual(self.act(application, 'arrive', hold=hold, name='跨月到岗人员', effective_on='2026-12-10').status_code, 400)
        self.assertEqual(application.arrivals.count(), 0)

    def test_late_review_changes_current_month_without_rewriting_closed_original_month(self):
        application = self.submit(kind='increase')
        next_period, _ = self.december()
        self.period.closed = True
        self.period.save()
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            self.assertEqual(self.act(application, 'approve').status_code, 302)
        self.approval.refresh_from_db()
        application.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)
        self.assertEqual(StaffingApproval.objects.get(department=self.department, period=next_period).headcount, 4)
        self.assertEqual(application.headcount_effect['effective_on'], '2026-12-10')

    def test_approved_reduction_does_not_appear_in_recruiting_stage_or_arrival_denominator(self):
        reduction = self.submit(kind='decrease')
        self.act(reduction, 'approve')
        page = self.client.get('/hiring/?month=2026-11')
        self.assertEqual(page.context['reserved'], 0)
        self.assertEqual(page.context['hiring_charts']['arrival']['total'], 0)
        self.assertEqual(len(page.context['waiting_holds']), 0)

    def test_newest_effective_quota_is_shared_by_staffing_dashboard(self):
        next_period, _ = self.december()
        self.client.force_login(self.reviewer)
        page = self.client.get(f'/headcount/planning/?month=2026-12&department={self.department.pk}')
        row = next(row for row in page.context['staffing_dashboard']['departments'] if row['id'] == self.department.pk)
        self.assertEqual(row['approved'], 3)
        self.assertEqual(next(job for job in row['jobs'] if job['name'] == '业务员')['approved'], 3)

    def test_recruitment_needs_jd_before_submission_and_reduction_does_not(self):
        self.client.force_login(self.applicant)
        values = dict(action='create', department=self.department.pk, period=self.period.pk,
            position='业务员', count=1, reason='业务变化', approver=self.reviewer.pk)
        for kind in ['recruitment', 'increase']:
            self.assertEqual(self.client.post('/hiring/', dict(values, kind=kind)).status_code, 400)
        self.assertEqual(StaffingRequest.objects.count(), 0)
        self.assertEqual(self.client.post('/hiring/', dict(values, kind='decrease')).status_code, 302)

    def test_cross_month_arrival_is_counted_only_in_actual_month(self):
        application = self.submit()
        self.act(application, 'approve')
        hold = self.hold(application, '12月真实到岗')
        self.december()
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            self.assertEqual(self.act(application, 'arrive', hold=hold, name='12月真实到岗', effective_on='2026-12-10').status_code, 302)
            for span, requested, arrived in [('11', 1, 0), ('12', 0, 1), ('q3', 0, 0), ('q4', 1, 1), ('year', 1, 1)]:
                with self.subTest(span=span):
                    stats = self.client.get('/hiring/', {'view': 'stats', 'year': 2026, 'span': span}).context['totals']
                    self.assertEqual((stats['requested'], stats['arrivals']), (requested, arrived))

    def test_carry_over_does_not_use_a_later_quota_to_rewrite_original_month(self):
        next_period, _ = self.december()
        StaffingApproval.objects.create(department=self.department, period=next_period,
            headcount=5, position_headcounts={'业务员': 5}, basis='12月确认')
        self.client.force_login(self.reviewer)
        row = next(row for row in self.client.get('/hiring/?month=2026-11').context['capacity_rows']
                   if row['department'].pk == self.department.pk)
        self.assertEqual(row['approved'], 3)

    def test_decrease_requires_vacancy_in_the_requested_position_not_only_the_group(self):
        self.approval.position_headcounts = {'业务员': 2, '设计师': 1}
        self.approval.save()
        application = self.submit(kind='decrease')
        self.assertEqual(self.act(application, 'approve').status_code, 400)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)

    def test_inherited_quota_change_invalidates_an_open_manual_edit(self):
        next_period, _ = self.december()
        self.client.force_login(self.reviewer)
        page = self.client.get(f'/headcount/planning/?month=2026-12&department={self.department.pk}')
        row = next(row for row in page.context['staffing_dashboard']['departments'] if row['id'] == self.department.pk)
        self.approval.headcount = 4
        self.approval.save()
        response = self.client.post('/headcount/approvals/', dict(department=self.department.pk, period=next_period.pk,
            headcount=3, basis='旧页面提交', version=row['approval_version']))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(StaffingApproval.objects.filter(department=self.department, period=next_period).exists())

    def test_inherited_quota_change_invalidates_an_import_preview(self):
        from workforce import planning_uploads as uploads
        next_period, _ = self.december()
        text = io.StringIO()
        writer = csv.DictWriter(text, fieldnames=uploads.HEADERS['staffing_approved'])
        writer.writeheader()
        writer.writerow({'业务组编号': self.department.pk, '组织名称': self.department.name,
                         '核定编制数': 3, '依据': '导入确认'})
        batch = uploads.preview(self.reviewer, SimpleUploadedFile('approval.csv', text.getvalue().encode('utf-8')),
            'staffing_approved', next_period, 'V1')
        self.assertEqual(batch.errors, [])
        self.approval.headcount = 4
        self.approval.save()
        with self.assertRaises(ValidationError):
            uploads.commit(self.reviewer, batch.pk)
        self.assertFalse(StaffingApproval.objects.filter(department=self.department, period=next_period).exists())

    def test_legacy_submission_endpoint_cannot_bypass_jd_requirement(self):
        self.client.force_login(self.applicant)
        response = self.client.post('/headcount/requests/', dict(department=self.department.pk,
            period=self.period.pk, kind='recruitment', position='业务员', count=1, reason='旧入口新申请'))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(StaffingRequest.objects.count(), 0)

    def test_arrival_rechecks_effective_month_after_reloading_application(self):
        from django.shortcuts import get_object_or_404
        from workforce.hiring import process
        application = self.submit()
        next_period, _ = self.december()

        def approval_commits_after_initial_read(*args, **kwargs):
            reference = get_object_or_404(*args, **kwargs)
            StaffingRequest.objects.filter(pk=application.pk).update(status='approved', effective_period=next_period)
            return reference

        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)), patch(
                'workforce.hiring.get_object_or_404', side_effect=approval_commits_after_initial_read):
            with self.assertRaises(ValidationError):
                process(self.reviewer, application.pk, 'arrive',
                    {'name': '不可在生效前到岗', 'effective_on': '2026-11-20'})
        self.assertEqual(application.arrivals.count(), 0)

    def test_worklists_follow_requests_across_months_and_keep_history(self):
        old = self.submit(status='completed', position='旧岗位')
        cancelled = self.submit(status='cancelled')
        rejected = self.submit(status='rejected')
        active = self.submit(status='approved', position='设计师')
        december, _ = self.december()
        pending = self.submit(period=december.pk, position='平面设计师')
        adjustment = self.submit(period=december.pk, kind='decrease')
        coworker = self.submit(created_by=self.reviewer, status='completed')
        self.period.closed = True
        self.period.save()

        def ids(view, **filters):
            page = self.client.get('/hiring/', dict(view=view, month='2025-01', **filters))
            self.assertEqual(page.status_code, 200)
            return [a.pk for a in page.context['applications']]

        self.assertEqual(ids('execution'), [pending.pk, active.pk])
        self.assertEqual(ids('execution', q='设计', status='approved'), [active.pk])
        self.assertEqual(ids('execution', status='history'), [coworker.pk, rejected.pk, cancelled.pk, old.pk])
        self.assertEqual(ids('my'), [adjustment.pk, pending.pk, active.pk, rejected.pk, cancelled.pk, old.pk])
        self.assertEqual(ids('adjustments'), [adjustment.pk])
        self.client.force_login(self.reviewer)
        self.assertEqual(ids('inbox', status='all'), [adjustment.pk, pending.pk])
        self.assertEqual(ids('inbox', q='设计'), [pending.pk])

    def test_statistics_count_effective_adjustments_and_respect_team_scope(self):
        december, _ = self.december()
        self.submit(kind='headcount_increase', effective_period=december, count=2,
                    headcount_effect={'effective_on': '2026-12-01'}, status='completed')
        self.submit(kind='decrease', status='rejected')
        self.submit(count=3)
        other = StaffingDepartment.objects.create(name='其他未授权组')
        self.submit(department_id=other.pk, count=50)
        for span, increase, requested in [('11', 0, 3), ('12', 2, 0), ('year', 2, 3)]:
            totals = self.client.get('/hiring/', dict(view='stats', year=2026, span=span)).context['totals']
            self.assertEqual((totals['increases'], totals['reductions'], totals['requested']), (increase, 0, requested))

    def test_overview_inbox_includes_pending_work_from_other_months(self):
        december, _ = self.december()
        request = self.submit(period=december.pk, kind='decrease')
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 10)):
            self.client.force_login(self.reviewer)
            home = self.client.get('/?month=2026-11')
            self.assertEqual(home.context['review_count'], 1)
            task = home.context['tasks'][0]
            self.assertNotIn('month=', task['url'])
            page = self.client.get(task['url'])
        self.assertEqual(page.context['selected_application'], request)
