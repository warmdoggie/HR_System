from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from workforce import models as m


class OrganizationWorkspaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('roster-admin', password=None)
        self.client.force_login(self.user)
        self.period = m.Period.objects.create(month=date(2026, 10, 1))
        self.group = m.StaffingDepartment.objects.get(name='美洲业务组')
        self.roster = m.StaffingRoster.objects.create(department=self.group, period=self.period,
            as_of=self.period.month, people_initialized=True)
        self.employee = m.Employee.objects.create(number='R01', name='测试成员')
        self.member = m.StaffingMember.objects.create(roster=self.roster, name=self.employee.name,
            employee=self.employee, employee_number='R01', position='运营', salary_grade='P2')
        self.url = f'/organization/?month=2026-10&org={self.group.organization_id}'
        self.snapshot = self.url + '&view=snapshot'

    def test_roster_shares_group_capacity_and_direct_movement_actions(self):
        m.StaffingApproval.objects.create(department=self.group, period=self.period, headcount=3, basis='核定')
        response = self.client.get(self.url + '&q=R01')
        self.assertContains(response, '测试成员')
        self.assertContains(response, f'member={self.member.pk}&amp;move_type=departure')
        self.assertEqual(response.context['totals']['available'], 2)
        quota = self.client.get(self.url + '&view=capacity')
        self.assertContains(quota, '核定编制')
        self.assertEqual(quota.context['totals'], response.context['totals'])

    @override_settings(SHARED_TEST_DATA=True)
    def test_viewer_cannot_edit_or_get_unassigned_group_members_from_shared_mode(self):
        viewer = get_user_model().objects.create_user('viewer')
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get('/organization/'), self.member.name)
        self.assertEqual(self.client.get(self.snapshot).status_code, 403)
        m.RevenueTeamAccess.objects.create(user=viewer, team=self.group.team)
        page = self.client.get(self.url)
        self.assertContains(page, self.member.name)
        self.assertNotContains(page, 'move_type=departure')
        self.assertEqual(self.client.get(self.snapshot).status_code, 403)

    def test_snapshot_previews_arrivals_departures_and_confirms_once(self):
        m.PersonnelMovement.objects.create(member=self.member, employee=self.employee, period=self.period,
            kind='arrival', effective_on=date(2026, 10, 6), to_department=self.group, before={},
            after={}, source_key='arrival-roster')
        self.member.left_on = date(2026, 10, 21)
        self.member.save()
        preview = self.client.get(self.snapshot)
        self.assertContains(preview, '测试成员')
        self.assertFalse(m.Assignment.objects.exists())
        row = preview.context['snapshot_rows'][0]
        self.assertEqual((row['start'], row['end']), (False, False))
        payload = {'token': preview.context['snapshot_token'], f'start_{self.member.pk}': '0',
                   f'end_{self.member.pk}': '0', f'counted_{self.member.pk}': '1'}
        self.assertEqual(self.client.post(self.snapshot, payload).status_code, 302)
        self.assertEqual(self.client.post(self.snapshot, payload).status_code, 409)
        saved = m.Assignment.objects.get()
        self.assertEqual((saved.employee, saved.organization, saved.grade), (self.employee, self.group.organization, 'P2'))
        self.assertFalse(saved.at_start or saved.at_end)
        self.assertIsNone(saved.on_duty_days)

    def test_recheck_roster_and_closed_period_before_commit(self):
        page = self.client.get(self.snapshot)
        self.assertEqual(page.status_code, 200)
        posted = {'token': page.context['snapshot_token'], f'start_{self.member.pk}': '1',
                  f'end_{self.member.pk}': '1', f'counted_{self.member.pk}': '1'}
        self.member.position = '设计师'
        self.member.save()
        self.assertEqual(self.client.post(self.snapshot, posted).status_code, 409)
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.client.post(self.snapshot, posted).status_code, 403)
        self.assertFalse(m.Assignment.objects.exists())

    def test_conflicting_assignment_and_unlinked_people_are_never_overwritten(self):
        m.Assignment.objects.create(employee=self.employee, period=self.period,
            organization=self.group.organization, position='原岗位', grade='P1', at_start=True, at_end=True)
        m.StaffingMember.objects.create(roster=self.roster, name='未关联成员')
        response = self.client.get(self.snapshot)
        self.assertContains(response, '归属或岗位职级不一致')
        self.assertContains(response, '待关联档案')
        self.assertNotContains(response, '确认生成')
        self.assertEqual(m.Assignment.objects.get().position, '原岗位')

    def test_inline_movement_keeps_invalid_input_in_the_editor(self):
        url = f'/movements/?month=2026-10&org={self.group.organization_id}&member={self.member.pk}'
        headers = {'X-Roster-Editor': '1'}
        editor = self.client.get(url, headers=headers)
        self.assertContains(editor, 'class="movement-form"')
        self.assertNotContains(editor, 'class="movement-ledger"')
        values = dict(member=self.member.pk, version=0, last_event=0, department=self.group.pk,
                      position=self.member.position, kind='departure', effective_on='2026-10-12', reason='')
        invalid = self.client.post(url, values, headers=headers)
        self.assertContains(invalid, 'class="errorlist"', status_code=400)
        self.assertNotContains(invalid, 'class="movement-ledger"', status_code=400)
        response = self.client.post(url, dict(values, reason='离职申请已确认'), headers=headers)
        self.assertEqual(response.json(), {'saved': True})
        self.member.refresh_from_db()
        self.assertEqual(self.member.left_on, date(2026, 10, 12))

    def test_tracked_first_day_and_late_supplement_have_distinct_start_flags(self):
        from workforce.staffing_history import save_day
        save_day(self.roster, self.period.month)
        late = m.Employee.objects.create(name='补录成员', number='R02')
        m.StaffingMember.objects.create(roster=self.roster, employee=late, name=late.name,
            employee_number=late.number, position='运营', salary_grade='P2')
        save_day(self.roster, date(2026, 10, 16))
        rows = self.client.get(self.snapshot).context['snapshot_rows']
        self.assertEqual([r['start'] for r in rows], [True, None])

    def test_snapshot_reuses_first_day_before_a_transfer_across_groups(self):
        from workforce.staffing_history import save_day
        save_day(self.roster, self.period.month)
        target = m.StaffingDepartment.objects.get(name='欧洲业务组')
        target_roster = m.StaffingRoster.objects.create(period=self.period, department=target,
            as_of=date(2026, 10, 9), people_initialized=True)
        self.member.roster = target_roster
        self.member.save()
        response = self.client.get('/organization/', dict(view='snapshot', org=target.organization_id))
        self.assertTrue(response.context['snapshot_rows'][0]['start'])

    def test_old_roster_does_not_expose_employee_terms_after_team_change(self):
        from django.contrib.auth.models import Permission
        hr = get_user_model().objects.create_user('limited-hr')
        m.AccountApplication.objects.create(user=hr, requested_role='hr', approved_role='hr', status='approved')
        hr.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        m.RevenueTeamAccess.objects.create(user=hr, team=self.group.team)
        m.Access.objects.create(user=hr, organization=self.group.organization, salary=True)
        later = m.Period.objects.create(month=date(2026, 11, 1))
        target = m.StaffingDepartment.objects.exclude(team=self.group.team).first()
        roster = m.StaffingRoster.objects.create(period=later, department=target, as_of=later.month,
                                                 people_initialized=True)
        moved = m.StaffingMember.objects.create(roster=roster, employee=self.employee, name=self.employee.name)
        m.PersonnelMovement.objects.create(period=later, member=moved, employee=self.employee, kind='transfer',
            from_department=self.group, to_department=target, effective_on=later.month, new_salary=12345,
            before={}, after={}, source_key='new-team')
        self.client.force_login(hr)
        self.assertNotContains(self.client.get(self.url), 'data-move href=')
        response = self.client.get('/movements/', {'month': '2026-10', 'member': self.member.pk},
            headers={'X-Roster-Editor': '1'})
        self.assertEqual(response.status_code, 404)
