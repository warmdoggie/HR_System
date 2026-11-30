from datetime import date
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings

from workforce import models as m
from workforce.services import organizations, require_scope


@override_settings(SHARED_TEST_DATA=True)
class SharedTestDataTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('测试查看者')
        self.application = m.AccountApplication.objects.create(user=self.user,
            requested_role='hrbp', approved_role='hrbp', status='approved')
        self.user.user_permissions.add(Permission.objects.get(codename='access_workspace'))
        self.owner = get_user_model().objects.create_superuser('测试提交者', password=None)
        self.period = m.Period.objects.create(month=date(2026, 11, 1))
        self.org = m.Organization.objects.create(code='SHARED-TEST', name='其他团队测试组织')
        self.batch = m.ImportBatch.objects.create(owner=self.owner, kind='cost',
            filename='其他同事测试.xlsx', committed=True)
        m.CostLine.objects.create(source_system='TEST', source_id='SHARED-1',
            organization=self.org, period=self.period, item='基本工资', amount=1234,
            kind='shared', batch=self.batch, source_row=2, note='测试数据')
        self.team = m.RevenueUnit.objects.create(name='其他测试团队', is_team=True)
        self.department = m.StaffingDepartment.objects.create(name='共享测试组', group='其他测试部门', team=self.team)
        roster = m.StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=date(2026, 11, 1), source='测试', first_organization='其他测试部门', people_initialized=True)
        m.StaffingMember.objects.create(roster=roster, name='测试成员甲', position='测试岗位')
        self.client.force_login(self.user)

    def test_other_organization_costs_and_exports_are_visible(self):
        for path in ['/costs/', '/costs/export/', '/analysis/']:
            response = self.client.get(path, {'month': '2026-11', 'org': self.org.pk})
            self.assertEqual(response.status_code, 200, path)
            self.assertContains(response, '1234' if path.endswith('export/') else '1,234')
        self.assertEqual(list(organizations(self.user)), [])
        with self.assertRaises(PermissionDenied):
            require_scope(self.user, self.org.pk, salary=True)

    @override_settings(SHARED_TEST_DATA=False)
    def test_switch_off_restores_existing_scope(self):
        self.assertEqual(self.client.get('/costs/?month=2026-11').status_code, 403)
        self.assertEqual(self.client.get('/budgets/?month=2026-11&division=其他测试部门').status_code, 403)

    def test_approval_workspace_and_active_status_are_required(self):
        from workforce.services import shared_test_data
        self.assertTrue(shared_test_data(get_user_model().objects.get(pk=self.user.pk)))
        self.user.user_permissions.clear()
        self.assertFalse(shared_test_data(get_user_model().objects.get(pk=self.user.pk)))
        self.assertRedirects(self.client.get('/'), '/account/', fetch_redirect_response=False)
        self.application.status = 'pending'
        self.application.save()
        self.assertRedirects(self.client.get('/costs/'), '/login/', fetch_redirect_response=False)
        self.user.is_active = False
        self.assertFalse(shared_test_data(self.user))

    def test_unregistered_and_anonymous_users_do_not_gain_shared_access(self):
        from workforce.services import shared_test_data
        legacy = get_user_model().objects.create_user('尚未注册审批的账号')
        self.assertFalse(shared_test_data(legacy))
        self.client.logout()
        self.assertEqual(self.client.get('/costs/').status_code, 302)

    def test_rosters_are_visible_without_enabling_team_editing(self):
        response = self.client.get('/headcount/planning/', {'month': '2026-11', 'department': self.department.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['staffing_dashboard']['departments'][0]['people'][0]['name'], '测试成员甲')
        self.assertFalse(response.context['staffing_editable'])
        response = self.client.post('/headcount/approvals/', {'period': self.period.pk,
            'department': self.department.pk, 'headcount': 8, 'basis': '越权测试'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(m.StaffingApproval.objects.filter(department=self.department).exists())

    def test_other_team_budget_and_saved_version_are_visible(self):
        from workforce.planning_uploads import saved_budgets
        record = m.PersonnelBudgetVersion.objects.create(department=self.department,
            year=2026, version='共享测试版本', batch=self.batch, rows=[])
        self.assertIn(record, saved_budgets(self.user, 2026, period=self.period))
        response = self.client.get('/budgets/', {'month': '2026-11', 'division': '其他测试部门'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([row['name'] for row in response.context['budget_departments']], ['共享测试组'])
        self.assertEqual(self.client.post('/budgets/?' + urlencode({
            'month': '2026-11', 'division': '其他测试部门'}), {'file': ''}).status_code, 405)

    def test_other_users_imports_are_read_only(self):
        response = self.client.get('/imports/', {'kind': 'cost', 'month': '2026-11', 'batch': self.batch.pk})
        self.assertContains(response, self.batch.filename)
        self.assertContains(response, '测试导入记录')
        self.assertNotContains(response, '<button>确认入账</button>')
        self.assertEqual(self.client.post('/imports/?month=2026-11', {
            'kind': 'cost', 'action': 'commit', 'batch': self.batch.pk}).status_code, 404)
        self.assertEqual(self.client.get('/admin/workforce/accountapplication/').status_code, 302)

    def test_planning_batch_preview_is_shared_but_commit_stays_with_owner(self):
        batch = m.ImportBatch.objects.create(owner=self.owner, kind='staffing_approved',
            filename='其他团队编制测试.xlsx', rows=[], errors=[],
            metadata={'period_id': self.period.pk, 'ids': [self.department.pk],
                'directory': [], 'baseline': [], 'preview_rows': [], 'version': '共享预览'})
        url = f'/planning-upload/staffing_approved/?month=2026-11&batch={batch.pk}'
        response = self.client.get(url)
        self.assertContains(response, batch.filename)
        self.assertNotContains(response, '<button>确认保存</button>')
        self.assertEqual(self.client.post(url, {'action': 'commit', 'batch': batch.pk}).status_code, 404)
        batch.refresh_from_db()
        self.assertFalse(batch.committed)

    def test_shared_legacy_preview_does_not_revalidate_with_viewers_write_scope(self):
        batch = m.ImportBatch.objects.create(owner=self.owner, kind='legacy',
            filename='旧格式测试.csv', rows=[dict(source_system='TEST', source_id='LEGACY-2',
                month='2026-11', org_code=self.org.code, employee_no='', item='共享费用',
                amount='90.00', kind='shared', note='测试数据')])
        response = self.client.get('/imports/', {'kind': 'legacy', 'batch': batch.pk, 'month': '2026-11'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['errors'], [])
        self.assertEqual(response.context['valid'], 1)
        self.assertEqual(response.context['total'], 90)

    def test_shared_view_has_an_empty_state_before_organizations_are_imported(self):
        m.CostLine.objects.all().delete()
        self.org.delete()
        response = self.client.get('/costs/?month=2026-11')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['lines'].paginator.count, 0)
