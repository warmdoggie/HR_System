from datetime import date

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase

from workforce import models


class RevenueTeamWorkflowTests(TestCase):
    def setUp(self):
        self.assertTrue(hasattr(models, 'RevenueTeamAccess'), '需要独立的团队编辑权限')
        self.assertTrue(hasattr(models, 'RevenueRevision'), '需要可查阅的不可覆盖版本')
        self.user = get_user_model().objects.create_user('yiwu-editor')
        self.period = models.Period.objects.create(month=date(2026, 11, 1))
        self.own = models.RevenueUnit.objects.get(name='义乌 toB', is_team=True)
        self.other = models.RevenueUnit.objects.get(name='杭州', is_team=True)
        models.RevenueTeamAccess.objects.create(user=self.user, team=self.own)
        self.client.force_login(self.user)

    def payload(self, team=None, amount='3000000'):
        team = team or self.own
        units = [team, *team.departments.all()]
        return {'action': 'save_revenue', 'team': team.pk,
                'unit_ids': ','.join(str(unit.pk) for unit in units),
                'start_date': '2026-11-01', 'end_date': '2026-11-30',
                **{f'value_{unit.pk}': amount if unit == team else '' for unit in units}}

    def test_entry_shows_first_team_targets_without_a_selection_step(self):
        response = self.client.get('/targets/?month=2026-11')
        self.assertIsNotNone(response.context['selected_revenue_team'])
        self.assertEqual(response.context['selected_revenue_team']['unit'], self.own)
        self.assertContains(response, f'name="value_{self.own.pk}"')
        self.assertNotContains(response, '选择团队')
        self.assertNotContains(response, '进入团队')

    def test_saved_order_sets_entry_priority_but_explicit_team_still_wins(self):
        self.client.cookies[f'revenue_team_order_{self.user.pk}'] = f'{self.other.pk},{self.own.pk}'
        response = self.client.get('/targets/?month=2026-11')
        self.assertIsNotNone(response.context['selected_revenue_team'])
        self.assertEqual(response.context['selected_revenue_team']['unit'], self.other)
        self.assertEqual([row['unit'].pk for row in response.context['revenue_teams']][:2],
                         [self.other.pk, self.own.pk])
        response = self.client.get(f'/targets/?month=2026-11&team={self.own.pk}')
        self.assertEqual(response.context['selected_revenue_team']['unit'], self.own)

    def test_saved_order_ignores_missing_and_duplicate_teams_and_other_accounts(self):
        key = f'revenue_team_order_{self.user.pk}'
        self.client.cookies[key] = f'unknown,{self.other.pk},{self.other.pk},999999'
        response = self.client.get('/targets/?month=2026-11')
        ordered = [row['unit'].pk for row in response.context['revenue_teams']]
        self.assertEqual(ordered[0], self.other.pk)
        self.assertEqual(len(ordered), 3)
        self.assertEqual(len(set(ordered)), 3)
        reader = get_user_model().objects.create_user('another-reader')
        self.client.force_login(reader)
        response = self.client.get('/targets/?month=2026-11')
        self.assertEqual(response.context['selected_revenue_team']['unit'], self.own)

    def test_selected_team_only_and_other_team_read_only(self):
        response = self.client.get(f'/targets/?month=2026-11&team={self.own.pk}')
        self.assertContains(response, 'name="value_')
        self.assertNotContains(response, f'name="value_{self.other.pk}"')
        models.RevenueGoal.objects.create(unit=self.other, period=self.period, value=123456)
        other = self.client.get(f'/targets/?month=2026-11&team={self.other.pk}')
        self.assertContains(other, '123,456.00')
        self.assertContains(other, '只读')
        self.assertNotContains(other, 'name="value_')

    def test_team_selection_keeps_the_same_three_team_controls(self):
        for team in [None, self.own, self.other]:
            url = '/targets/?month=2026-11' + (f'&team={team.pk}' if team else '')
            response = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
            self.assertContains(response, 'data-revenue-selector', count=1)
            self.assertContains(response, 'data-revenue-team=', count=3)
            self.assertContains(response, 'data-revenue-content', count=1)

    def test_old_organization_link_returns_to_team_permissions(self):
        org = models.Organization.objects.create(code='OLD-SCOPE', name='原有筛选部门')
        models.Access.objects.create(user=self.user, organization=org)
        admin = get_user_model().objects.create_superuser('scope-admin', password='test-password')
        for user in [self.user, admin]:
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(
                    f'/targets/?month=2026-11&org={org.pk}&team={self.own.pk}', follow=True)
                self.assertRedirects(response, f'/targets/?month=2026-11&team={self.own.pk}')
                self.assertContains(response, f'name="value_{self.own.pk}"')
                editable = {row['unit'].pk: row['can_edit'] for row in response.context['revenue_teams']}
                self.assertTrue(editable[self.own.pk])
                self.assertEqual(editable[self.other.pk], user.is_superuser)

    def test_changing_url_or_post_does_not_grant_edit_permission(self):
        result = self.client.post(f'/targets/?month=2026-11&team={self.other.pk}', self.payload(self.other))
        self.assertEqual(result.status_code, 403)
        self.assertFalse(models.RevenueGoal.objects.exists())
        self.assertFalse(models.RevenueRevision.objects.exists())

    def test_own_save_creates_immutable_full_snapshot_and_keeps_team_selected(self):
        first = self.client.post('/targets/?month=2026-11', self.payload())
        self.assertEqual(first.status_code, 302)
        self.assertIn(f'team={self.own.pk}', first.url)
        self.client.post('/targets/?month=2026-11', self.payload(amount='3000001'))
        versions = list(models.RevenueRevision.objects.filter(team=self.own).order_by('version'))
        self.assertEqual([v.version for v in versions], [1, 2])
        self.assertEqual(versions[0].user, self.user)
        self.assertEqual(versions[0].after[0]['value'], '3000000.00')
        self.assertEqual(versions[1].before, versions[0].after)
        self.assertEqual(versions[1].after[0]['value'], '3000001.00')
        with self.assertRaises(ValidationError):
            versions[0].save()
        response = self.client.get(f'/targets/?month=2026-11&team={self.own.pk}')
        self.assertContains(response, 'yiwu-editor')
        self.assertContains(response, 'V2')
        self.assertContains(response, '3,000,001.00')

    def test_date_only_edit_also_creates_version(self):
        self.client.post('/targets/?month=2026-11', self.payload())
        payload = self.payload()
        payload['end_date'] = '2026-12-01'
        self.client.post('/targets/?month=2026-11', payload)
        revision = models.RevenueRevision.objects.get(team=self.own, version=2)
        self.assertEqual(revision.after[0]['end_date'], '2026-12-01')

    def test_team_only_save_preserves_department_amount_and_dates(self):
        department = models.RevenueUnit.objects.create(name='渠道部门', parent=self.own)
        goal = models.RevenueGoal.objects.create(
            unit=department, period=self.period, value=800000,
            start_date=date(2026, 11, 5), end_date=date(2026, 12, 15))
        payload = self.payload()
        payload['scope'] = 'team'
        del payload[f'value_{department.pk}']
        response = self.client.post('/targets/?month=2026-11', payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.own).value, 3000000)
        goal.refresh_from_db()
        self.assertEqual((goal.value, goal.start_date, goal.end_date),
                         (800000, date(2026, 11, 5), date(2026, 12, 15)))
        revision = models.RevenueRevision.objects.get(team=self.own)
        self.assertEqual(revision.user, self.user)
        self.assertEqual(revision.before[1], revision.after[1])

    def test_closed_month_or_bad_input_never_creates_version(self):
        self.client.post('/targets/?month=2026-11', self.payload(amount='-1'))
        self.assertFalse(models.RevenueRevision.objects.exists())
        self.period.closed = True
        self.period.save()
        self.client.post('/targets/?month=2026-11', self.payload())
        self.assertFalse(models.RevenueRevision.objects.exists())

    def test_repeated_save_still_leaves_a_record(self):
        for _ in range(2):
            self.client.post('/targets/?month=2026-11', self.payload())
        self.assertEqual(models.RevenueRevision.objects.filter(team=self.own).count(), 2)

    def test_admin_department_rename_is_versioned_even_for_one_character(self):
        self.client.post('/targets/?month=2026-11', self.payload())
        department = models.RevenueUnit.objects.create(name='渠道一部', parent=self.own)
        admin = get_user_model().objects.create_superuser('admin-owner', password='test-password')
        self.client.force_login(admin)
        result = self.client.post(f'/admin/workforce/revenueunit/{department.pk}/change/', {
            'name': '渠道二部', 'parent': self.own.pk, 'organization': '', '_save': '保存',
        })
        self.assertEqual(result.status_code, 302)
        revision = models.RevenueRevision.objects.filter(team=self.own).first()
        self.assertEqual(revision.user, admin)
        self.assertIn('渠道一部', [row['name'] for row in revision.before])
        self.assertIn('渠道二部', [row['name'] for row in revision.after])

    def test_organization_access_cannot_bypass_team_permission_for_unassigned_goals(self):
        org = models.Organization.objects.create(code='LEGACY', name='待归属组织')
        models.Access.objects.create(user=self.user, organization=org)
        unit = models.RevenueUnit.objects.create(name=org.name, organization=org)
        for payload in [
            {'action': 'save_revenue_department', 'unit': unit.pk, f'value_{unit.pk}': '1'},
            {'organization': org.pk, 'metric': 'revenue', 'value': '1', 'basis': ''},
        ]:
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 403)
        self.assertFalse(models.RevenueGoal.objects.exists())
