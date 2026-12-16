from datetime import date
from importlib import import_module
from unittest.mock import patch

from django.apps import apps
from django.test import TestCase

from workforce.models import Audit, Organization, Period, Plan, StaffingMember, StaffingRequest, StaffingRoster
from . import test_hiring


class HiringWaitingTests(TestCase):
    setUp = test_hiring.HiringTests.setUp
    create_request = test_hiring.HiringTests.create_request
    act = test_hiring.HiringTests.act

    def approve(self, **values):
        application = self.create_request(**values)
        self.assertEqual(self.act(application, 'approve', review_reason='同意').status_code, 302)
        return application

    def wait(self, application, name='待到岗甲'):
        response = self.act(application, 'wait', name=name, expected_on='2026-11-25')
        self.assertEqual(response.status_code, 302, response.content[:200])
        return application.holds.latest('pk')

    def capacity(self):
        return next(r for r in self.client.get('/hiring/?month=2026-11').context['capacity_rows']
                    if r['department'].pk == self.department.pk)

    def test_approval_does_not_reserve_before_a_person_is_waiting(self):
        self.approve()
        self.assertEqual((self.capacity()['reserved'], self.capacity()['available']), (0, 2))

    def test_wait_release_and_replacement_do_not_change_actual_or_approved(self):
        application = self.approve(count=1)
        hold = self.wait(application)
        self.assertEqual((self.capacity()['actual'], self.capacity()['reserved'], self.capacity()['available']), (1, 1, 1))
        self.assertEqual(self.act(application, 'release', hold=hold.pk, review_reason='未按约到岗').status_code, 302)
        application.refresh_from_db()
        hold.refresh_from_db()
        self.assertEqual((application.status, hold.status, hold.release_reason), ('approved', 'released', '未按约到岗'))
        self.assertEqual((self.capacity()['actual'], self.capacity()['reserved'], self.capacity()['available']), (1, 0, 2))
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.headcount, 3)
        self.wait(application, '替补乙')
        self.assertEqual(application.holds.filter(status='waiting').count(), 1)
        self.assertTrue(Audit.objects.filter(detail__operation='release', detail__hold_id=hold.pk).exists())

    def test_confirm_converts_one_hold_to_one_actual_person_once(self):
        application = self.approve(count=1)
        hold = self.wait(application)
        response = self.act(application, 'arrive', hold=hold.pk, name=hold.name, effective_on='2026-11-20')
        self.assertEqual(response.status_code, 302, response.content[:200])
        hold.refresh_from_db()
        application.refresh_from_db()
        self.assertEqual((hold.status, application.status), ('arrived', 'completed'))
        self.assertEqual(application.arrivals.get().hold_id, hold.pk)
        self.assertEqual((self.capacity()['actual'], self.capacity()['reserved'], self.capacity()['available']), (2, 0, 1))
        self.assertEqual(self.act(application, 'arrive', hold=hold.pk, name=hold.name, effective_on='2026-11-20').status_code, 400)
        self.assertEqual(StaffingMember.objects.filter(name=hold.name).count(), 1)

    def test_wait_requires_name_date_and_request_and_job_capacity(self):
        self.approval.position_headcounts = {'业务员': 2}
        self.approval.save()
        application = self.approve(count=1)
        for values in [dict(name='', expected_on='2026-11-25'), dict(name='甲', expected_on='bad'),
                       dict(name='甲', expected_on='2026-11-19')]:
            self.assertEqual(self.act(application, 'wait', **values).status_code, 400)
        self.wait(application)
        self.assertEqual(self.act(application, 'wait', name='超需求', expected_on='2026-11-25').status_code, 400)
        another = self.create_request(count=1)
        # A current position hold also blocks the next approval for that position.
        self.assertEqual(self.act(another, 'approve', review_reason='同意').status_code, 400)

    def test_direct_arrival_wrong_hold_name_and_release_without_reason_are_blocked(self):
        application = self.approve(count=1)
        other = self.approve(count=1)
        hold = self.wait(application)
        for target, action, values in [
            (application, 'arrive', dict(name='绕过待到岗', effective_on='2026-11-20')),
            (other, 'arrive', dict(hold=hold.pk, name=hold.name, effective_on='2026-11-20')),
            (application, 'arrive', dict(hold=hold.pk, name='换人', effective_on='2026-11-20')),
            (application, 'release', dict(hold=hold.pk, review_reason='')),
        ]:
            self.assertEqual(self.act(target, action, **values).status_code, 400)
        self.assertEqual(application.arrivals.count(), 0)
        self.assertEqual(application.holds.get().status, 'waiting')

    def test_cancel_releases_all_waiting_but_keeps_arrived_people(self):
        application = self.approve()
        first = self.wait(application)
        second = self.wait(application, '待到岗乙')
        self.assertEqual(self.act(application, 'arrive', hold=first.pk, name=first.name, effective_on='2026-11-20').status_code, 302)
        self.assertEqual(self.act(application, 'cancel', review_reason='取消剩余需求').status_code, 302)
        second.refresh_from_db()
        self.assertEqual((second.status, second.release_reason), ('released', '取消剩余需求'))
        self.assertEqual((self.capacity()['actual'], self.capacity()['reserved']), (2, 0))

    def test_waiting_is_carried_and_resolves_in_actual_month(self):
        application = self.approve(count=1)
        hold = self.wait(application)
        period = Period.objects.create(month=date(2026, 12, 1))
        roster = StaffingRoster.objects.create(department=self.department, period=period,
            as_of=period.month, positions={'业务员': 1}, source='已核对', people_initialized=True)
        StaffingMember.objects.create(roster=roster, name='已有人员', position='业务员')
        with patch('django.utils.timezone.localdate', return_value=date(2026, 12, 5)):
            row = next(r for r in self.client.get('/hiring/?month=2026-12').context['capacity_rows']
                       if r['department'].pk == self.department.pk)
            self.assertEqual((row['reserved'], row['available']), (1, 1))
            self.assertEqual(self.act(application, 'arrive', hold=hold.pk, name=hold.name, effective_on='2026-12-05').status_code, 302)
            self.assertEqual(application.arrivals.get().member.roster_id, roster.pk)
            self.assertEqual(self.client.get('/hiring/?view=stats&year=2026&span=12').context['totals']['arrivals'], 1)

    def test_selected_group_shows_real_position_capacity_and_prefills_application(self):
        self.approval.position_headcounts = {'业务员': 3, '新岗位': 0}
        self.approval.save()
        application = self.approve(count=1)
        self.wait(application)
        page = self.client.get(f'/hiring/?month=2026-11&department={self.department.pk}')
        jobs = {r['name']: r for r in page.context['position_rows']}
        self.assertEqual((jobs['业务员']['approved'], jobs['业务员']['actual'],
                          jobs['业务员']['reserved'], jobs['业务员']['available']), (3, 1, 1, 1))
        self.assertEqual(jobs['新岗位']['available'], 0)
        page = self.client.get(f'/hiring/?new=1&department={self.department.pk}&position=业务员')
        self.assertEqual(page.context['request_form'].initial['position'], '业务员')

    def test_unknown_position_quota_is_not_fabricated_from_group_total(self):
        page = self.client.get(f'/hiring/?month=2026-11&department={self.department.pk}')
        job = next(r for r in page.context['position_rows'] if r['name'] == '业务员')
        self.assertIsNone(job['approved'])
        self.assertIsNone(job['available'])

    def test_legacy_approved_position_quota_is_enforced_as_shown_in_details(self):
        organization = Organization.objects.create(code='waiting-legacy', name='岗位核定来源')
        self.department.revenue_unit.organization = organization
        self.department.revenue_unit.save()
        Plan.objects.create(organization=organization, period=self.period, position='业务员', grade='P1',
            headcount=1, approved=True, basis='原岗位核定')
        page = self.client.get(f'/hiring/?month=2026-11&department={self.department.pk}')
        job = next(r for r in page.context['position_rows'] if r['name'] == '业务员')
        self.assertEqual((job['approved'], job['actual'], job['available']), (1, 1, 0))
        application = self.create_request(count=1)
        self.assertEqual(self.act(application, 'approve', review_reason='岗位已满').status_code, 400)

    def test_position_detail_uses_initialized_people_instead_of_stale_summary(self):
        self.roster.positions = {'业务员': 99}
        self.roster.save()
        page = self.client.get(f'/hiring/?month=2026-11&department={self.department.pk}')
        self.assertEqual(next(r for r in page.context['position_rows'] if r['name'] == '业务员')['actual'], 1)

    def test_position_available_is_limited_by_shared_group_capacity(self):
        self.approval.position_headcounts = {'业务员': 3}
        self.approval.save()
        for name in ['其他岗位甲', '其他岗位乙']:
            StaffingMember.objects.create(roster=self.roster, name=name, position='设计师')
        page = self.client.get(f'/hiring/?month=2026-11&department={self.department.pk}')
        job = next(r for r in page.context['position_rows'] if r['name'] == '业务员')
        self.assertEqual((job['approved'], job['actual'], job['available']), (3, 1, 0))

    def test_legacy_migration_keeps_remaining_reserved_seats_without_inventing_names(self):
        application = self.approve()
        migration = import_module('workforce.migrations.0036_recruitment_holds')
        migration.preserve_reservations(apps, None)
        self.assertEqual(application.holds.filter(name='', status='waiting').count(), 2)
        self.assertEqual(self.capacity()['reserved'], 2)
