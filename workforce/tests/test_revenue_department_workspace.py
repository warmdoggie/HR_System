from datetime import date
from html.parser import HTMLParser
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from workforce import models


class RevenueFormParser(HTMLParser):
    def __init__(self, html, form_class):
        super().__init__()
        self.in_form = False
        self.values = {}
        self.form_class = form_class
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.in_form = self.form_class in attrs.get('class', '').split()
        if self.in_form and tag == 'input' and 'name' in attrs and 'disabled' not in attrs:
            self.values[attrs['name']] = attrs.get('value', '')

    def handle_endtag(self, tag):
        if tag == 'form':
            self.in_form = False


class RevenueSetupGuideTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('revenue-setup-admin', password=None)
        self.client.force_login(self.user)
        self.period = models.Period.objects.create(month=date(2026, 11, 1))
        self.team = models.RevenueUnit.objects.get(name='义乌 toB', is_team=True)
        self.pages = [reverse('targets'), reverse('admin:workforce_revenueunit_add'),
                      reverse('admin:workforce_revenueunit_change', args=[self.team.pk])]

    def test_unfilled_goals_show_same_guide_on_workspace_and_team_forms(self):
        models.RevenueGoal.objects.create(unit=self.team, period=self.period)
        for path in self.pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, f'data-revenue-setup="1:{self.user.pk}"')
                self.assertContains(response, '经营目标填报层级')
                self.assertContains(response, '请联系管理员')

    def test_explicit_zero_goal_counts_as_filled(self):
        models.RevenueGoal.objects.create(unit=self.team, period=self.period, value=0)
        for path in self.pages:
            with self.subTest(path=path):
                self.assertNotContains(self.client.get(path), 'data-revenue-setup=')

    def test_registration_defaults_to_team_without_organization(self):
        path = reverse('admin:workforce_revenueunit_add')
        response = self.client.get(path)
        form = response.context['adminform'].form
        self.assertTrue(form['is_team'].value())
        self.assertNotIn('organization', form.fields)
        result = self.client.post(path, {'name': '新业务团队', 'is_team': 'on', '_save': '保存'})
        self.assertEqual(result.status_code, 302)
        team = models.RevenueUnit.objects.get(name='新业务团队')
        self.assertTrue(team.is_team)
        self.assertIsNone(team.organization_id)

    def test_renaming_group_preserves_organization_without_showing_field(self):
        org = models.Organization.objects.create(name='渠道核算部门', code='CHANNEL')
        group = models.RevenueUnit.objects.create(name='渠道组', parent=self.team, organization=org)
        path = reverse('admin:workforce_revenueunit_change', args=[group.pk])
        self.assertNotIn('organization', self.client.get(path).context['adminform'].form.fields)
        result = self.client.post(path, {'name': '渠道业务组', 'parent': self.team.pk, '_save': '保存'})
        self.assertEqual(result.status_code, 302)
        group.refresh_from_db()
        self.assertEqual((group.name, group.organization_id), ('渠道业务组', org.pk))


class RevenueDepartmentWorkspaceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('business-owner')
        self.period = models.Period.objects.create(month=date(2026, 11, 1))
        self.team = models.RevenueUnit.objects.get(name='义乌 toB', is_team=True)
        self.other = models.RevenueUnit.objects.get(name='义乌 toC', is_team=True)
        models.RevenueTeamAccess.objects.create(user=self.user, team=self.team)
        self.client.force_login(self.user)

    def form(self, team=None, scope='team'):
        response = self.client.get(f'/targets/?month=2026-11&team={(team or self.team).pk}')
        form_class = {'team': 'revenue-overall-form', 'departments': 'revenue-departments-form',
                      'add': 'revenue-add-department-form'}[scope]
        return RevenueFormParser(response.content.decode(), form_class).values

    def test_confirmed_departments_are_seeded_without_goal_amounts(self):
        self.assertEqual(list(self.team.departments.values_list('name', flat=True)), [
            '美洲业务组', '欧洲业务组', '欧亚组', '国际站包材项目部',
            '国际站现货轻定制组', '中东业务组', '国际站渠道部',
            '产品法规部', '产品研发部', '产品开发部',
        ])
        self.assertEqual(list(self.other.departments.values_list('name', flat=True)), [
            '亚马逊渠道部', 'TikTok渠道部', 'Temu渠道部', '独立站渠道部', '沃尔玛渠道部',
        ])
        self.assertFalse(models.RevenueGoal.objects.exists())

    def test_rendered_forms_save_independently_with_distinct_revision_actions(self):
        payload = self.form()
        departments = list(self.team.departments.all())
        self.assertEqual(len(departments), 10)
        self.assertEqual({key for key in payload if key.startswith('value_')},
                         {f'value_{self.team.pk}'})
        payload.update(start_date='2026-11-05', end_date='2026-12-15')
        payload[f'value_{self.team.pk}'] = '1000000'
        result = self.client.post('/targets/?month=2026-11', payload)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.team).value, 1000000)
        self.assertFalse(models.RevenueGoal.objects.filter(unit__parent=self.team).exists())
        first = models.RevenueRevision.objects.get(team=self.team)
        self.assertEqual(first.action, '保存整体营收目标')
        payload = self.form(scope='departments')
        self.assertNotIn(f'value_{self.team.pk}', payload)
        self.assertNotIn('start_date', payload)
        for unit in departments:
            payload[f'value_{unit.pk}'] = '100000'
        payload[f'value_{departments[-1].pk}'] = '100000'
        payload.update(start_date='bad', end_date='2027-12-15')
        payload[f'value_{self.team.pk}'] = '-1'
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=self.team).value, 1000000)
        self.assertEqual(sum(models.RevenueGoal.objects.filter(unit__parent=self.team)
                             .values_list('value', flat=True)), 1000000)
        version = models.RevenueRevision.objects.get(team=self.team, version=2)
        self.assertEqual(version.before, first.after)
        self.assertEqual(version.action, '保存部门营收目标')
        self.assertEqual(version.user, self.user)
        self.assertEqual(len(version.after), 11)
        self.assertTrue(all(row['start_date'] == '2026-11-05' and row['end_date'] == '2026-12-15'
                            for row in version.after))
        payload[f'value_{departments[0].pk}'] = '100001'
        self.client.post('/targets/?month=2026-11', payload)
        second = models.RevenueRevision.objects.get(team=self.team, version=3)
        self.assertEqual(second.before, version.after)
        self.assertEqual(second.after[1]['value'], '100001.00')

    def test_unfilled_new_departments_do_not_report_a_date_conflict(self):
        models.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000000,
            start_date=date(2026, 11, 5), end_date=date(2026, 12, 15))
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        self.assertNotContains(response, '期限不同')

    def test_team_rename_keeps_department_form_and_seeding_is_non_destructive(self):
        self.team.name = '义乌 toB 新名称'
        self.team.save()
        department = self.team.departments.first()
        models.RevenueGoal.objects.create(unit=department, period=self.period, value=654321)
        count = models.RevenueUnit.objects.count()
        seed = import_module('workforce.migrations.0012_seed_revenue_departments').seed_departments
        seed(apps, SimpleNamespace(connection=connection))
        self.assertEqual(models.RevenueUnit.objects.count(), count)
        self.assertEqual(models.RevenueGoal.objects.get(unit=department).value, 654321)
        payload = self.form(scope='departments')
        self.assertIn(f'value_{department.pk}', payload)

    def test_invalid_department_rejects_department_batch_and_blank_differs_from_zero(self):
        payload = self.form(scope='departments')
        department = self.team.departments.first()
        self.assertIsNotNone(department)
        payload[f'value_{self.team.pk}'] = '1000000'
        payload[f'value_{department.pk}'] = '-1'
        result = self.client.post('/targets/?month=2026-11', payload)
        self.assertEqual(result.status_code, 200)
        self.assertFalse(models.RevenueGoal.objects.exists())
        self.assertFalse(models.RevenueRevision.objects.exists())
        payload[f'value_{department.pk}'] = '0'
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 302)
        self.assertEqual(models.RevenueGoal.objects.get(unit=department).value, 0)
        self.assertIsNone(models.RevenueGoal.objects.get(unit=self.team.departments.last()).value)
        self.assertFalse(models.RevenueGoal.objects.filter(unit=self.team).exists())

    def test_overall_save_ignores_department_values_and_preserves_their_dates(self):
        department = self.team.departments.first()
        goal = models.RevenueGoal.objects.create(unit=department, period=self.period, value=600,
            start_date=date(2026, 11, 1), end_date=date(2026, 11, 30))
        payload = self.form()
        payload.update(start_date='2026-11-05', end_date='2026-12-15')
        payload[f'value_{self.team.pk}'] = '1000'
        payload[f'value_{department.pk}'] = '-1'
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 302)
        goal.refresh_from_db()
        self.assertEqual((goal.value, goal.start_date, goal.end_date),
                         (600, date(2026, 11, 1), date(2026, 11, 30)))
        version = models.RevenueRevision.objects.get(team=self.team)
        self.assertEqual(version.action, '保存整体营收目标')
        self.assertEqual(version.before[1:], version.after[1:])

    def test_closed_period_rejects_both_saves_and_unknown_scope_does_not_save(self):
        for scope in ['team', 'departments']:
            payload = self.form(scope=scope)
            payload['scope'] = 'unknown'
            self.client.post('/targets/?month=2026-11', payload)
        self.assertFalse(models.RevenueGoal.objects.exists())
        self.period.closed = True
        self.period.save()
        for scope in ['team', 'departments']:
            self.client.post('/targets/?month=2026-11', {
                'action': 'save_revenue', 'team': self.team.pk, 'scope': scope,
            })
        self.assertFalse(models.RevenueRevision.objects.exists())

    def test_other_team_departments_remain_read_only(self):
        department = self.other.departments.first()
        self.assertIsNotNone(department)
        models.RevenueGoal.objects.create(unit=department, period=self.period, value=123456)
        response = self.client.get(f'/targets/?month=2026-11&team={self.other.pk}')
        self.assertContains(response, department.name)
        self.assertContains(response, '123,456.00')
        self.assertNotContains(response, 'name="value_')
        payload = self.form()
        payload['team'] = str(self.other.pk)
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 403)

    def test_hangzhou_waits_for_confirmed_list_and_keeps_existing_department_data(self):
        team = models.RevenueUnit.objects.get(name='杭州', is_team=True)
        models.RevenueTeamAccess.objects.create(user=self.user, team=team)
        department = team.departments.first()
        goal = models.RevenueGoal.objects.create(unit=department, period=self.period, value=987654)
        payload = self.form(team)
        self.assertEqual({key for key in payload if key.startswith('value_')}, {f'value_{team.pk}'})
        payload[f'value_{team.pk}'] = '2000000'
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 302)
        goal.refresh_from_db()
        self.assertEqual(goal.value, 987654)

    def test_add_department_only_changes_directory_and_records_actor(self):
        goal = models.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000000,
            start_date=date(2026, 11, 5), end_date=date(2026, 12, 15))
        organizations = models.Organization.objects.count()
        payload = self.form(scope='add')
        self.assertEqual(payload.get('action'), 'add_revenue_department')
        payload.update(name='  渠道合作部  ', start_date='bad')
        payload[f'value_{self.team.pk}'] = '1'
        result = self.client.post('/targets/?month=2026-11', payload)
        self.assertEqual(result.status_code, 302)
        department = self.team.departments.get(name='渠道合作部')
        self.assertFalse(models.RevenueGoal.objects.filter(unit=department).exists())
        goal.refresh_from_db()
        self.assertEqual((goal.value, goal.start_date, goal.end_date),
                         (1000000, date(2026, 11, 5), date(2026, 12, 15)))
        self.assertEqual(models.Organization.objects.count(), organizations + 1)
        self.assertEqual(department.organization_id, department.staffing_department.organization_id)
        version = models.RevenueRevision.objects.get(team=self.team)
        self.assertEqual(version.user, self.user)
        self.assertEqual(version.action, '添加部门')
        self.assertNotIn(department.pk, [row['unit_id'] for row in version.before])
        self.assertIn(department.pk, [row['unit_id'] for row in version.after])
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 200)
        self.assertEqual(self.team.departments.filter(name='渠道合作部').count(), 1)
        self.assertEqual(models.RevenueRevision.objects.count(), 1)

    def test_department_total_and_per_capita_save_and_archive_independently_of_team(self):
        whole = models.RevenueGoal.objects.create(unit=self.team, period=self.period, value=1000000,
            start_date=date(2026, 11, 5), end_date=date(2026, 12, 15))
        department = self.team.departments.first()
        payload = self.form(scope='departments')
        self.assertIn(f'per_capita_{department.pk}', payload)
        payload[f'value_{department.pk}'] = '250000.25'
        payload[f'per_capita_{department.pk}'] = '50000.05'
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 302)
        goal = models.RevenueGoal.objects.get(unit=department, period=self.period)
        self.assertEqual(str(goal.per_capita_value), '50000.05')
        self.assertEqual(str(goal.value), '250000.25')
        self.assertEqual((goal.start_date, goal.end_date), (whole.start_date, whole.end_date))
        revision = models.RevenueRevision.objects.get(team=self.team)
        saved = next(row for row in revision.after if row['unit_id'] == department.pk)
        self.assertEqual(saved['per_capita_value'], '50000.05')
        whole_payload = self.form()
        whole_payload[f'value_{self.team.pk}'] = '2000000'
        whole_payload[f'per_capita_{department.pk}'] = '-1'
        self.assertEqual(self.client.post('/targets/?month=2026-11', whole_payload).status_code, 302)
        goal.refresh_from_db()
        self.assertEqual(str(goal.per_capita_value), '50000.05')
        self.assertEqual(str(goal.value), '250000.25')
        payload[f'per_capita_{department.pk}'] = ''
        self.client.post('/targets/?month=2026-11', payload)
        goal.refresh_from_db()
        self.assertIsNone(goal.per_capita_value)
        payload[f'per_capita_{department.pk}'] = '0'
        self.client.post('/targets/?month=2026-11', payload)
        goal.refresh_from_db()
        self.assertEqual(goal.per_capita_value, 0)
        readonly = self.client.get(f'/targets/?month=2026-11&team={self.other.pk}')
        self.assertContains(readonly, '人均营收目标')
        self.assertNotContains(readonly, 'name="per_capita_')

    def test_invalid_per_capita_rejects_entire_save_and_keeps_inputs(self):
        department = self.team.departments.first()
        payload = self.form(scope='departments')
        self.assertIn(f'per_capita_{department.pk}', payload)
        payload[f'value_{department.pk}'] = '100000'
        for value in ['-1', '1.001', '100000000000000', 'abc']:
            payload[f'per_capita_{department.pk}'] = value
            response = self.client.post('/targets/?month=2026-11', payload)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, f'value="{value}"')
            self.assertFalse(models.RevenueGoal.objects.exists())
            self.assertFalse(models.RevenueRevision.objects.exists())

    def test_add_department_requires_team_permission_and_open_period(self):
        response = self.client.get(f'/targets/?month=2026-11&team={self.other.pk}')
        self.assertNotContains(response, 'data-add-department')
        payload = {'action': 'add_revenue_department', 'team': self.other.pk, 'name': '无权限部门'}
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 403)
        self.period.closed = True
        self.period.save()
        response = self.client.get(f'/targets/?month=2026-11&team={self.team.pk}')
        self.assertNotContains(response, 'data-add-department')
        payload['team'] = self.team.pk
        self.client.post('/targets/?month=2026-11', payload)
        self.assertFalse(models.RevenueUnit.objects.filter(name='无权限部门').exists())
        self.assertFalse(models.RevenueRevision.objects.exists())

    def test_first_added_department_enables_pending_team_without_changing_old_goals(self):
        team = models.RevenueUnit.objects.get(name='杭州', is_team=True)
        models.RevenueTeamAccess.objects.create(user=self.user, team=team)
        existing = team.departments.first()
        goal = models.RevenueGoal.objects.create(unit=existing, period=self.period, value=123456)
        payload = self.form(team, scope='add')
        payload['name'] = '杭州直播部'
        self.assertEqual(self.client.post('/targets/?month=2026-11', payload).status_code, 302)
        team.refresh_from_db()
        self.assertTrue(team.department_targets_enabled)
        self.assertTrue(team.departments.filter(name='杭州直播部').exists())
        goal.refresh_from_db()
        self.assertEqual(goal.value, 123456)
        self.assertEqual(models.RevenueGoal.objects.count(), 1)


class RevenueDivisionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('division-target-owner', password=None)
        self.client.force_login(self.user)
        self.period = models.Period.objects.create(month=date(2026, 11, 1))
        self.team = models.RevenueUnit.objects.get(is_team=True, name='义乌 toB')

    def test_product_departments_reuse_the_directory_and_start_without_targets(self):
        for name in ['产品法规部', '产品研发部', '产品开发部']:
            with self.subTest(name=name):
                unit = self.team.departments.get(name=name)
                department = models.StaffingDepartment.objects.get(team=self.team, name=name)
                self.assertEqual(department.revenue_unit_id, unit.pk)
                self.assertEqual(department.group, '产品项目事业部')
                self.assertEqual(department.method, 'ratio')
        self.assertFalse(models.RevenueGoal.objects.exists())

    def test_target_entries_are_classified_without_changing_totals_or_ids(self):
        sales = self.team.departments.get(name='美洲业务组')
        channel = self.team.departments.get(name='国际站渠道部')
        product = self.team.departments.get(name='产品研发部')
        for unit, value in [(sales, 100), (channel, 50), (product, 0)]:
            models.RevenueGoal.objects.create(unit=unit, period=self.period, value=value)
        response = self.client.get('/targets/', dict(month='2026-11', team=self.team.pk))
        row = response.context['selected_revenue_team']
        names = {item['unit'].name: item['group'] for item in row['departments']}
        self.assertEqual(names['美洲业务组'], '业务客户事业部')
        self.assertEqual(names['国际站渠道部'], '渠道运营部')
        self.assertEqual(names['产品研发部'], '产品项目事业部')
        self.assertEqual(row['department_total'], 150)
        self.assertContains(response, 'data-department-group="产品项目事业部"')
        self.assertEqual(row['unit_ids'], ','.join(str(unit.pk) for unit in [self.team, *self.team.departments.all()]))

    def test_migration_is_repeatable_and_preserves_existing_data_and_links(self):
        seed = import_module('workforce.migrations.0027_tob_product_revenue_departments').link_product_departments
        product = self.team.departments.get(name='产品法规部')
        models.RevenueGoal.objects.create(unit=product, period=self.period, value=1234, basis='原始依据')
        department = models.StaffingDepartment.objects.get(revenue_unit=product)
        department.revenue_unit = None
        department.save(update_fields=['revenue_unit'])
        counts = (models.RevenueUnit.objects.count(), models.StaffingDepartment.objects.count())
        seed(apps, SimpleNamespace(connection=connection))
        self.assertEqual(counts, (models.RevenueUnit.objects.count(), models.StaffingDepartment.objects.count()))
        self.assertEqual(models.RevenueGoal.objects.get(unit=product).value, 1234)
        department.refresh_from_db()
        self.assertEqual(department.revenue_unit_id, product.pk)
        self.assertEqual(department.method, 'ratio')


class UnifiedRevenueNamesTests(TestCase):
    def test_migration_keeps_target_and_staffing_identity_and_existing_values(self):
        rename = import_module('workforce.migrations.0028_unify_tob_department_names').unify_names
        team = models.RevenueUnit.objects.get(is_team=True, name='义乌 toB')
        period = models.Period.objects.create(month=date(2026, 11, 1))
        for old, new in [('包材业务组', '国际站包材项目部'), ('欧亚与亚太业务组', '欧亚组')]:
            unit = team.departments.get(name=new)
            department = models.StaffingDepartment.objects.get(revenue_unit=unit)
            unit.name, department.name = old, old
            unit.save(update_fields=['name'])
            department.save(update_fields=['name'])
            goal = models.RevenueGoal.objects.create(unit=unit, period=period, value='123.45', per_capita_value='10.00')
            approval = models.StaffingApproval.objects.create(department=department, period=period, headcount=3, basis='原核定')
            counts = (models.RevenueUnit.objects.count(), models.StaffingDepartment.objects.count())
            rename(apps, SimpleNamespace(connection=connection))
            rename(apps, SimpleNamespace(connection=connection))
            unit.refresh_from_db()
            department.refresh_from_db()
            goal.refresh_from_db()
            approval.refresh_from_db()
            self.assertEqual((unit.name, department.name), (new, new))
            self.assertEqual(department.revenue_unit_id, unit.pk)
            self.assertEqual(goal.unit_id, unit.pk)
            self.assertEqual(str(goal.value), '123.45')
            self.assertEqual((approval.department_id, approval.headcount), (department.pk, 3))
            self.assertEqual(counts, (models.RevenueUnit.objects.count(), models.StaffingDepartment.objects.count()))
