from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from workforce import models as m
from workforce.hiring import capacity_rows


@patch('django.utils.timezone.localdate', return_value=date(2027, 1, 12))
class CarryRosterTests(TestCase):
    url = '/organization/carry/?month=2027-01'

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('carry-admin', password=None)
        self.client.force_login(self.admin)
        self.previous = m.Period.objects.create(month=date(2026, 12, 1), closed=True)
        self.period = m.Period.objects.create(month=date(2027, 1, 1))
        self.group = m.StaffingDepartment.objects.get(name='美洲业务组')
        self.source = self.roster(self.group)
        self.person = m.Employee.objects.create(name='测试同事', number='C01')
        self.member = m.StaffingMember.objects.create(roster=self.source, employee=self.person,
            name=self.person.name, employee_number='C01', position='运营', business_level='L2',
            salary_grade='P3', identity_hash='private-id', identity_tail='3516', version=3)
        self.target = m.StaffingRoster.objects.filter(period=self.period)

    def roster(self, group):
        m.StaffingApproval.objects.create(period=self.previous, department=group, headcount=3, basis='年初核定')
        return m.StaffingRoster.objects.create(period=self.previous, department=group,
            as_of=date(2026, 12, 28), source='历史', people_initialized=True)

    def preview(self, url=None):
        response = self.client.get(url or self.url)
        self.assertEqual(response.status_code, 200)
        return response

    def test_confirm_creates_first_day_roster_without_new_hires_or_financial_records(self, clock):
        m.StaffingMember.objects.create(roster=self.source, name='离职同事', left_on=date(2026, 12, 31))
        page = self.preview()
        self.assertContains(page, self.person.name)
        self.assertNotContains(page, '离职同事')
        self.assertNotContains(page, 'private-id')
        self.assertNotContains(page, 'P3')
        self.assertFalse(self.target.exists())
        payload = {'token': page.context['carry_token'], 'groups': [self.group.pk]}
        self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        roster = self.target.get()
        copied = roster.members.get()
        self.assertEqual((roster.as_of, roster.positions, roster.people_initialized),
                         (self.period.month, {'运营': 1}, True))
        self.assertEqual((copied.employee, copied.employee_number, copied.identity_hash, copied.identity_tail,
                          copied.salary_grade, copied.business_level, copied.version),
                         (self.person, 'C01', 'private-id', '3516', 'P3', 'L2', 0))
        self.assertEqual(roster.days.get(day=self.period.month).people[0]['id'], copied.pk)
        self.assertEqual(capacity_rows([self.group], self.period)[0]['available'], 2)
        self.assertTrue(self.client.get('/organization/?month=2027-01&view=snapshot').context['snapshot_rows'][0]['start'])
        self.assertEqual(self.client.post(self.url, payload).status_code, 409)
        self.assertEqual(self.source.members.count(), 2)
        self.assertEqual(m.Employee.objects.count(), 1)
        self.assertFalse(m.PersonnelMovement.objects.exists())
        self.assertFalse(m.Assignment.objects.exists())
        self.assertEqual(m.Audit.objects.filter(action='沿用上月花名册').count(), 1)

    def test_overview_groups_missing_rosters_and_allows_partial_selection(self, clock):
        other = m.StaffingDepartment.objects.create(name='另一组', team=self.group.team)
        self.roster(other)
        home = self.client.get('/?month=2027-01')
        self.assertContains(home, '沿用上月花名册', count=1)
        self.assertContains(self.client.get('/organization/?month=2027-01'), '沿用上月花名册')
        token = self.preview().context['carry_token']
        self.assertEqual(self.client.post(self.url, {'token': token, 'groups': [other.pk]}).status_code, 302)
        self.assertEqual(self.target.get().department, other)
        self.assertFalse(self.target.get().members.exists())
        page = self.preview()
        self.assertNotContains(page, other.name)
        self.assertEqual(self.client.post(self.url, {'token': page.context['carry_token'],
            'groups': [self.group.pk]}).status_code, 302)
        self.assertNotContains(self.client.get('/?month=2027-01'), '沿用上月花名册')

    def test_changed_source_or_new_target_invalidates_preview(self, clock):
        token = self.preview().context['carry_token']
        self.member.position = '新岗位'
        self.member.save()
        payload = {'token': token, 'groups': [self.group.pk]}
        self.assertEqual(self.client.post(self.url, payload).status_code, 409)
        self.assertFalse(self.target.exists())
        payload['token'] = self.preview().context['carry_token']
        self.target.create(period=self.period, department=self.group, source='已填', as_of=self.period.month,
                           positions={'现有人数': 2})
        self.assertEqual(self.client.post(self.url, payload).status_code, 409)
        self.assertEqual(self.target.get().positions, {'现有人数': 2})

    def test_no_skipping_months_future_or_closed_writes(self, clock):
        m.Period.objects.create(month=date(2027, 2, 1))
        self.assertEqual(self.client.get('/organization/carry/?month=2027-02').status_code, 403)
        token = self.preview().context['carry_token']
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.client.post(self.url, {'token': token, 'groups': [self.group.pk]}).status_code, 403)
        self.assertFalse(self.target.exists())
        self.period.closed = False
        self.period.save()
        self.previous.month = date(2026, 11, 1)
        self.previous.save()
        self.assertNotContains(self.preview(), self.person.name)

    def test_summary_only_and_inactive_groups_are_not_copied(self, clock):
        self.source.people_initialized = False
        self.source.positions = {'运营': 22}
        self.source.save()
        other = m.StaffingDepartment.objects.create(name='停用业务组', is_active=False)
        self.roster(other)
        self.assertEqual(self.preview().context['carry_groups'], [])

    def test_existing_person_elsewhere_blocks_group_without_overwriting_either(self, clock):
        group = m.StaffingDepartment.objects.create(name='本月调入组')
        existing = self.target.create(period=self.period, department=group, source='独立登记',
                                      as_of=self.period.month, people_initialized=True)
        m.StaffingMember.objects.create(roster=existing, employee=self.person, name=self.person.name)
        page = self.preview()
        self.assertContains(page, '需核对')
        self.assertNotEqual(self.client.post(self.url, {'token': page.context['carry_token'],
            'groups': [self.group.pk]}).status_code, 302)
        self.assertEqual(self.target.count(), 1)

    @override_settings(SHARED_TEST_DATA=True)
    def test_scoped_hr_cannot_add_other_groups_or_reuse_a_token_across_scopes(self, clock):
        other = m.StaffingDepartment.objects.create(name='无权限组')
        self.roster(other)
        user = get_user_model().objects.create_user('carry-hr')
        m.RevenueTeamAccess.objects.create(user=user, team=self.group.team)
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        m.AccountApplication.objects.create(user=user, requested_role='hr', approved_role='hr', status='approved')
        user.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        page = self.preview()
        self.assertNotContains(page, other.name)
        payload = {'token': page.context['carry_token'], 'groups': [other.pk]}
        self.assertNotEqual(self.client.post(self.url, payload).status_code, 302)
        payload['groups'] = [self.group.pk]
        self.assertEqual(self.client.post(self.url + f'&org={self.group.organization_id}', payload).status_code, 409)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        self.assertEqual(self.target.get().department, self.group)
