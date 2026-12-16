from datetime import date
from decimal import Decimal

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from workforce.models import AccountApplication, Access, Audit, Employee, PersonnelMovement, RevenueTeamAccess, StaffingApproval, StaffingMember, StaffingRequest, RecruitmentHold
from django.contrib.auth.models import Permission
from . import test_staffing_movements, test_hiring_waiting


class PersonnelLedgerTests(TestCase):
    setUp = test_staffing_movements.StaffingMovementTests.setUp
    adjust = test_staffing_movements.StaffingMovementTests.adjust
    rows = test_staffing_movements.StaffingMovementTests.rows
    def model(self):
        return apps.get_model('workforce', 'PersonnelMovement')

    def post_movement(self, **overrides):
        values = dict(member=self.member.pk, version=self.member.version, last_event=0,
            kind='regularization', effective_on='2026-11-12', reason='转正通知已确认',
            previous_status='probation', previous_grade='L2', old_salary='7000',
            department=self.source.pk, position='业务员', job_grade='L2', new_salary='7500')
        return self.client.post(f'/movements/?month={self.period}', values | overrides)


    def test_roster_opens_the_shared_movement_editor_for_the_person_and_date(self):
        response = self.client.get('/headcount/planning/', {'department': self.source.pk, 'date': '2026-11-12'})
        roster = next(row for row in response.context['staffing_dashboard']['departments']
                      if row['id'] == self.source.pk)
        link = next(person for person in roster['people']
                    if person['id'] == self.member.pk).get('movement_url')
        self.assertIsNotNone(link)
        editor = self.client.get(link)
        self.assertEqual(editor.context['selected_member'], self.member)
        self.assertEqual(editor.context['form'].initial['kind'], 'transfer')
        self.assertEqual(editor.context['form'].initial['effective_on'], date(2026, 11, 12))
        self.assertEqual(editor.context['selected_org'], str(self.source.organization_id))

    def test_shared_editor_can_transfer_business_level_before_position_is_known(self):
        self.member.position = ''
        self.member.save(update_fields=['position'])

        response = self.post_movement(kind='transfer', business_level='L3', position='')

        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.business_level, 'L3')
        self.assertEqual(self.model().objects.get().after['position'], '')
    def test_regularization_records_salary_difference_without_changing_headcount(self):
        response = self.post_movement()
        self.assertEqual(response.status_code, 302)
        record = self.model().objects.get()
        self.assertEqual((record.kind, record.employee_id), ('regularization', self.employee.pk))
        self.assertEqual(record.before['employment_status'], 'probation')
        self.assertEqual(record.after['employment_status'], 'regular')
        self.assertEqual((record.old_salary, record.new_salary, record.salary_change),
                         (Decimal('7000'), Decimal('7500'), Decimal('500')))
        self.assertEqual(self.rows('2026-11-12')[self.source.pk]['actual'], 1)
        self.assertNotIn('7500', str(list(Audit.objects.values_list('detail', flat=True))))

    def test_person_picker_groups_only_authorized_current_members(self):
        from workforce.models import StaffingDepartment, StaffingRoster
        outside = StaffingDepartment.objects.create(name='不可见部门')
        roster = StaffingRoster.objects.create(department=outside, period=self.period,
            as_of=self.period.month, source='权限测试', people_initialized=True)
        StaffingMember.objects.create(roster=roster, name='不可见人员', position='保密岗位')
        self.hr()
        response = self.client.get('/movements/', {'month': str(self.period), 'member': self.member.pk})
        self.assertContains(response, 'id="movement-department"')
        self.assertEqual(response.context['picker_department'], str(self.source.pk))
        self.assertEqual(list(response.context['picker_departments']), [self.source])
        self.assertFalse(response.context['form'].fields['department'].queryset.filter(pk=outside.pk).exists())
        self.assertFalse(response.context['members'].filter(roster__department=outside).exists())
        self.assertNotContains(response, '不可见人员')

    def test_duplicate_submission_does_not_repeat_transition(self):
        self.assertEqual(self.post_movement().status_code, 302)
        self.assertEqual(self.post_movement().status_code, 409)
        self.assertEqual(self.model().objects.count(), 1)

    def test_promotion_keeps_business_level_separate(self):
        response = self.post_movement(kind='promotion', job_grade='L3', previous_status='regular')
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.business_level, 'L2')
        self.assertEqual(self.model().objects.get().after['job_grade'], 'L3')

    def test_salary_change_zero_is_known_and_unknown_is_not_zero(self):
        self.assertEqual(self.post_movement(kind='salary', old_salary='0', new_salary='100').status_code, 302)
        self.assertEqual(self.model().objects.get().salary_change, Decimal('100'))

    def test_invalid_transition_and_date_do_not_write(self):
        for values in [dict(previous_status='regular'), dict(effective_on='2026-11-09'),
                       dict(effective_on='2026-11-21'), dict(reason=''),
                       dict(kind='salary', new_salary=''), dict(kind='salary', new_salary='7000'),
                       dict(kind='promotion', job_grade='L2'), dict(kind='arrival')]:
            with self.subTest(values=values):
                self.assertEqual(self.post_movement(**values).status_code, 400)
        self.assertFalse(self.model().objects.exists())

    def test_closed_month_does_not_write(self):
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.post_movement().status_code, 400)
        self.assertFalse(self.model().objects.exists())

    def test_legacy_transfer_and_departure_are_in_ledger_but_baseline_is_not_arrival(self):
        self.assertEqual(self.adjust(department=self.target.pk).status_code, 200)
        row = self.model().objects.get()
        self.assertEqual(row.kind, 'transfer')
        self.assertEqual(row.before['department'], self.source.pk)
        self.assertEqual(row.after['department'], self.target.pk)
        self.assertIsNone(row.salary_change)
        self.assertEqual(self.adjust(version=1, department=self.target.pk, change_kind='departure').status_code, 200)
        self.assertEqual(list(self.model().objects.order_by('pk').values_list('kind', flat=True)), ['transfer', 'departure'])

    @override_settings(SHARED_TEST_DATA=True)
    def test_salary_is_redacted_without_salary_permission_and_not_shared_globally(self):
        self.assertEqual(self.post_movement().status_code, 302)
        viewer = get_user_model().objects.create_user('ledger-viewer')
        RevenueTeamAccess.objects.create(user=viewer, team=self.source.team)
        self.client.force_login(viewer)
        response = self.client.get('/movements/?month=2026-11')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.member.name)
        self.assertNotContains(response, '7,500')
        self.assertNotContains(response, '7500')
        self.assertIsNone(response.context['records'][0]['new_salary'])
        self.assertEqual(self.post_movement().status_code, 403)
        outsider = get_user_model().objects.create_user('ledger-outsider')
        self.client.force_login(outsider)
        response = self.client.get('/movements/?month=2026-11')
        self.assertNotContains(response, self.member.name)

    def test_latest_terms_cannot_be_overwritten_by_stale_baseline(self):
        self.assertEqual(self.post_movement().status_code, 302)
        record = self.model().objects.get()
        self.member.refresh_from_db()
        response = self.post_movement(kind='salary', last_event=record.pk, previous_status='regular',
            old_salary='7000', new_salary='8000')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.model().objects.count(), 1)

    def test_list_filters_and_detail_preserve_original_values(self):
        self.assertEqual(self.post_movement().status_code, 302)
        record = self.model().objects.get()
        response = self.client.get('/movements/', {'month': '2026-11', 'q': self.member.name, 'kind': 'regularization'})
        self.assertEqual(len(response.context['records']), 1)
        self.assertContains(response, '7,500.00')
        self.assertEqual(len(self.client.get('/movements/?month=2026-11&kind=departure').context['records']), 0)
        self.assertEqual(self.client.post('/movements/?month=2026-11', {'action': 'delete', 'id': record.pk}).status_code, 400)
        self.assertTrue(self.model().objects.filter(pk=record.pk).exists())

    def hr(self, salary=False):
        user = get_user_model().objects.create_user('ledger-hr')
        AccountApplication.objects.create(user=user, requested_role='hr', approved_role='hr', status='approved')
        user.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        RevenueTeamAccess.objects.create(user=user, team=self.source.team)
        if salary:
            Access.objects.create(user=user, organization=self.source.organization, salary=True)
        self.client.force_login(user)
        return user

    def test_hr_without_salary_can_transfer_but_cannot_inject_pay(self):
        self.hr()
        self.assertEqual(self.post_movement(kind='transfer', department=self.target.pk).status_code, 403)
        self.assertEqual(self.post_movement(kind='transfer', department=self.target.pk,
            old_salary='', new_salary='').status_code, 302)
        self.assertIsNone(self.model().objects.get().new_salary)

    def test_salary_permission_must_cover_both_departments(self):
        self.hr(salary=True)
        self.assertEqual(self.post_movement(kind='transfer', department=self.target.pk).status_code, 403)
        self.assertFalse(self.model().objects.exists())

        response = self.client.get('/movements/', {
            'month': str(self.period), 'member': self.member.pk, 'move_type': 'transfer',
        })

        self.assertContains(response, f'data-salary-departments="{self.source.pk}"')
        self.assertEqual(self.post_movement(kind='transfer', department=self.target.pk,
            old_salary='', new_salary='').status_code, 302)

    def test_transfer_respects_waiting_recruitment_capacity(self):
        StaffingApproval.objects.filter(department=self.target).update(headcount=1)
        application = StaffingRequest.objects.create(department=self.target, period=self.period, kind='recruitment',
            position='业务员', count=1, reason='招聘', status='approved', created_by=self.owner)
        hold = RecruitmentHold.objects.create(application=application, name='待到岗', status='waiting', created_by=self.owner)
        from django.utils import timezone
        from datetime import datetime
        RecruitmentHold.objects.filter(pk=hold.pk).update(created_at=timezone.make_aware(datetime(2026, 11, 10)))
        self.assertEqual(self.post_movement(kind='transfer', department=self.target.pk).status_code, 400)
        self.member.refresh_from_db()
        self.assertEqual(self.member.roster.department_id, self.source.pk)
        self.assertFalse(self.model().objects.exists())

    def test_baseline_registration_is_not_an_arrival(self):
        response = self.client.post('/headcount/people/', dict(action='register', period=self.period.pk,
            department=self.source.pk, name='补录同事', position='业务员', effective_on='2026-11-12'))
        self.assertEqual(response.status_code, 201)
        self.assertFalse(self.model().objects.exists())

    def test_salary_event_cannot_erase_a_known_salary(self):
        self.assertEqual(self.post_movement().status_code, 302)
        latest = self.model().objects.get()
        self.member.refresh_from_db()
        self.assertEqual(self.post_movement(kind='promotion', last_event=latest.pk, previous_status='regular',
            old_salary='7500', new_salary='', job_grade='L3').status_code, 400)

    def test_employee_history_visible_after_cross_month_link(self):
        self.assertEqual(self.post_movement().status_code, 302)
        self.member.refresh_from_db()
        from workforce.models import Period, StaffingRoster
        december = Period.objects.create(month=date(2026, 12, 1))
        roster = StaffingRoster.objects.create(period=december, department=self.source, as_of=date(2026, 12, 1),
                                               source='次月导入', people_initialized=True)
        member = StaffingMember.objects.create(roster=roster, name=self.member.name, employee=self.employee,
                                               position='业务员')
        response = self.client.get(f'/movements/?month=2026-12&member={member.pk}')
        self.assertEqual(response.context['form'].initial['previous_status'], 'regular')
        self.assertEqual(response.context['form'].initial['old_salary'], Decimal('7500'))

    def test_historical_backfill_keeps_source_snapshot_and_is_idempotent(self):
        from importlib import import_module
        from importlib.util import find_spec
        name = 'workforce.migrations.0040_backfill_personnel_movements'
        self.assertIsNotNone(find_spec(name), '历史异动尚未接入台账')
        self.assertEqual(self.adjust(department=self.target.pk, position='历史岗位').status_code, 200)
        audit = Audit.objects.get(action='调整编制人员')
        self.model().objects.all().delete()
        StaffingMember.objects.filter(pk=self.member.pk).update(position='后来的岗位')
        backfill = import_module(name).backfill
        from django.db import connection
        from types import SimpleNamespace
        editor = SimpleNamespace(connection=connection)
        backfill(apps, editor)
        backfill(apps, editor)
        row = self.model().objects.get()
        self.assertEqual(row.after['position'], '历史岗位')
        self.assertEqual(row.created_at, audit.created_at)
        self.assertEqual(row.before['department'], self.source.pk)
        self.assertEqual(row.source_key, f'audit-{audit.pk}')

    def test_old_adjustment_entry_cannot_copy_future_terms_into_previous_month(self):
        self.assertEqual(self.post_movement().status_code, 302)
        from workforce.models import Period, StaffingRoster
        october = Period.objects.create(month=date(2026, 10, 1))
        roster = StaffingRoster.objects.create(period=october, department=self.source, as_of=date(2026, 10, 1),
                                               source='历史基线', people_initialized=True)
        member = StaffingMember.objects.create(roster=roster, name=self.member.name, employee=self.employee,
                                               position='业务员', business_level='L2')
        response = self.adjust(period=october.pk, member=member.pk, change_kind='departure', effective_on='2026-10-20')
        self.assertEqual(response.status_code, 400)
        member.refresh_from_db()
        self.assertIsNone(member.left_on)
        self.assertEqual(self.model().objects.count(), 1)

    def test_rehire_does_not_inherit_departed_status_or_previous_salary(self):
        from workforce.personnel import record_movement
        from workforce.staffing_history import member_state
        from workforce.models import Period, StaffingRoster
        from unittest.mock import patch
        self.assertEqual(self.post_movement().status_code, 302)
        self.assertEqual(self.adjust(version=1, change_kind='departure', effective_on='2026-11-13').status_code, 200)
        self.period = Period.objects.create(month=date(2026, 12, 1))
        roster = StaffingRoster.objects.create(period=self.period, department=self.source, as_of=date(2026, 12, 1),
            source='次月返聘', people_initialized=True)
        rehired = StaffingMember.objects.create(roster=roster, name=self.member.name, employee=self.employee,
                                               position='业务员')
        row = record_movement(self.owner, rehired, 'arrival', date(2026, 12, 1), {}, member_state(rehired), 'arrival-test')
        self.assertEqual(row.after['employment_status'], '')
        self.assertEqual(row.after['job_grade'], '')
        self.assertIsNone(row.new_salary)
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 20)):
            self.assertEqual(self.post_movement(member=rehired.pk, last_event=row.pk, effective_on='2026-12-15').status_code, 302)


class HiringLedgerTests(TestCase):
    setUp = test_hiring_waiting.HiringWaitingTests.setUp
    create_request = test_hiring_waiting.HiringWaitingTests.create_request
    act = test_hiring_waiting.HiringWaitingTests.act
    approve = test_hiring_waiting.HiringWaitingTests.approve
    wait = test_hiring_waiting.HiringWaitingTests.wait

    def test_arrival_backfill_uses_registration_before_same_day_transfer(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.db import connection
        application = self.approve(count=1)
        hold = self.wait(application)
        self.assertEqual(self.act(application, 'arrive', hold=hold.pk, name=hold.name,
                                 effective_on='2026-11-20').status_code, 302)
        member = application.arrivals.get().member
        original_position = member.position
        member.employee = Employee.objects.create(number='ARRIVAL-01', name=member.name)
        member.save(update_fields=['employee'])
        response = self.client.post('/headcount/people/', dict(action='update', period=self.period.pk,
            member=member.pk, version=member.version, department=self.department.pk, name=member.name,
            employee_number=member.employee_number, position='同日调整后的岗位', business_level=member.business_level,
            effective_on='2026-11-20', change_kind='transfer', reason='同日岗位调整'))
        self.assertEqual(response.status_code, 200)
        PersonnelMovement.objects.all().delete()
        backfill = import_module('workforce.migrations.0040_backfill_personnel_movements').backfill
        backfill(apps, SimpleNamespace(connection=connection))
        self.assertEqual(PersonnelMovement.objects.get(kind='arrival').after['position'], original_position)

    def test_hiring_arrival_creates_one_linked_event(self):
        application = self.approve(count=1)
        hold = self.wait(application)
        self.assertEqual(self.act(application, 'arrive', hold=hold.pk, name=hold.name,
                                 effective_on='2026-11-20').status_code, 302)
        model = apps.get_model('workforce', 'PersonnelMovement')
        row = model.objects.get()
        self.assertEqual((row.kind, row.source_key), ('arrival', f'arrival-{application.arrivals.get().pk}'))
        self.assertEqual(row.member_id, application.arrivals.get().member_id)
        self.assertEqual(row.before, {})
        self.assertIsNone(row.old_salary)
        self.assertIsNone(row.new_salary)
