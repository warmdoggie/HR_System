from datetime import date
from html import unescape
import re
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase

from workforce.models import (Audit, ImportBatch, Organization, Period, PersonnelBudgetVersion,
                              StaffingDepartment, StaffingMember, StaffingRoster)


class FoundationTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('owner', password='Test-owner-password-928!')
        self.client.force_login(self.owner)

    def test_import_navigation_works_from_admin_without_month_context(self):
        Period.objects.create(month=date(2026, 11, 1))
        for path in ['/admin/workforce/output/add/', '/?month=2026-11']:
            response = self.client.get(path)
            href = unescape(re.search(r'href="([^"]+)" aria-label="数据导入"', response.content.decode()).group(1))
            self.assertEqual(urlsplit(href).path, '/imports/')
            self.assertEqual(parse_qs(urlsplit(href).query)['kind'], ['people'])
            self.assertEqual(self.client.get(href).status_code, 200)

    def test_foundation_directory_explains_business_records_in_chinese(self):
        response = self.client.get('/admin/')
        self.assertContains(response, '组织与人员')
        self.assertContains(response, '月度人员归属')
        self.assertContains(response, '账号与权限')
        self.assertContains(response, '经营概览')
        self.assertNotContains(response, '>Assignments<')
        for path in ['/admin/workforce/organization/', '/admin/workforce/organization/add/',
                     '/admin/workforce/plan/', '/admin/workforce/assignment/add/', '/admin/auth/user/']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_directory_only_links_to_records_the_staff_member_can_access(self):
        staff = get_user_model().objects.create_user('limited-staff', is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label='workforce', codename='view_organization'))
        self.client.force_login(staff)
        response = self.client.get('/admin/')
        self.assertContains(response, '/admin/workforce/organization/')
        self.assertNotContains(response, '/admin/workforce/costline/')
        self.assertNotContains(response, '/admin/auth/user/')
        self.assertEqual(self.client.get('/admin/workforce/costline/').status_code, 403)

    def test_organization_can_still_be_saved_and_ordinary_hrbp_cannot_manage_it(self):
        response = self.client.post('/admin/workforce/organization/add/', {'code': 'NEW', 'name': '新部门', '_save': '保存'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Organization.objects.filter(code='NEW').exists())
        hrbp = get_user_model().objects.create_user('bp')
        self.client.force_login(hrbp)
        self.assertEqual(self.client.get('/admin/').status_code, 302)

    def actual_roster(self):
        period = Period.objects.create(month=date(2026, 11, 1))
        department = StaffingDepartment.objects.get(name='货品处理包装部')
        roster = StaffingRoster.objects.create(department=department, period=period,
            as_of=date(2026, 11, 12), first_organization='订单统筹事业部', source='花名册.xlsx',
            positions={'包装主管': 1}, people_initialized=True)
        person = StaffingMember.objects.create(roster=roster, name='花名册核对员', position='包装主管')
        return roster, person

    def test_foundation_uses_actual_roster_and_retains_accounting_records(self):
        self.actual_roster()
        response = self.client.get('/admin/')
        self.assertContains(response, '/admin/workforce/staffingdepartment/')
        self.assertContains(response, '/admin/workforce/staffingmember/')
        self.assertContains(response, '/admin/workforce/staffingroster/')
        self.assertContains(response, '/admin/workforce/staffingrequest/')
        self.assertContains(response, '/admin/workforce/personnelbudgetversion/')
        self.assertNotContains(response, '财务资料待补充')
        self.assertContains(response, '核算与兼容台账')
        self.assertEqual(Organization.objects.count(), StaffingDepartment.objects.count())
        self.assertFalse(StaffingDepartment.objects.filter(organization__isnull=True).exists())

    def test_empty_install_links_to_current_business_sources_before_roster_import(self):
        from workforce.templatetags.hr import foundation_groups
        response = self.client.get('/admin/')
        primary = [card['object_name'] for group in foundation_groups(response.context_data)
                   if group.get('primary') for card in group['cards']]
        for name in ['StaffingDepartment', 'StaffingMember', 'StaffingRoster', 'StaffingApproval',
                     'RevenueGoal', 'PersonnelBudgetVersion']:
            self.assertIn(name, primary)
        for name in ['Organization', 'Assignment', 'Plan', 'Budget']:
            self.assertNotIn(name, primary)

    def test_latest_month_is_visible_even_without_a_roster_and_get_does_not_reopen(self):
        Period.objects.create(month=date(2026, 10, 1))
        current = Period.objects.create(month=date(2026, 11, 1), closed=True)
        page = self.client.get('/admin/')
        self.assertTrue('2026-11' in page.content.decode())
        self.assertTrue(f'/admin/workforce/period/{current.pk}/change/' in page.content.decode())
        self.client.get(f'/admin/workforce/period/{current.pk}/change/')
        current.refresh_from_db()
        self.assertTrue(current.closed)
        self.assertEqual(Period.objects.count(), 2)

    def test_period_can_be_reopened_without_changing_date_and_is_audited(self):
        period = Period.objects.create(month=date(2026, 11, 1), closed=True)
        page = self.client.get(f'/admin/workforce/period/{period.pk}/change/')
        self.assertEqual(page.context['adminform'].form['closed'].value(), True)
        response = self.client.post(f'/admin/workforce/period/{period.pk}/change/',
            {'month': '2026-11-01', 'closed': 'False', '_save': '保存'})
        self.assertEqual(response.status_code, 302)
        period.refresh_from_db()
        self.assertFalse(period.closed)
        self.assertEqual(period.month, date(2026, 11, 1))
        audit = Audit.objects.get(action='管理资料更新', detail__model='workforce.Period')
        self.assertEqual(audit.detail['before']['closed'], 'True')
        self.assertEqual(audit.detail['after']['closed'], 'False')

    def test_period_viewer_cannot_reopen_and_csrf_is_required(self):
        period = Period.objects.create(month=date(2026, 11, 1), closed=True)
        staff = get_user_model().objects.create_user('month-viewer', is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename='view_period'))
        self.client.force_login(staff)
        page = self.client.get('/admin/')
        self.assertContains(page, '已关账')
        self.assertNotContains(page, '重新开放填报')
        self.assertEqual(self.client.post(f'/admin/workforce/period/{period.pk}/change/',
            {'month': '2026-11-01', 'closed': 'False', '_save': '保存'}).status_code, 403)
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        self.assertEqual(browser.post(f'/admin/workforce/period/{period.pk}/change/',
            {'month': '2026-11-01', 'closed': 'False', '_save': '保存'}).status_code, 403)
        period.refresh_from_db()
        self.assertTrue(period.closed)

    def test_annual_budget_admin_reads_same_saved_versions_and_cannot_overwrite_them(self):
        batch = ImportBatch.objects.create(owner=self.owner, kind='personnel_budget', committed=True)
        department = StaffingDepartment.objects.first()
        version = PersonnelBudgetVersion.objects.create(department=department, year=2026, version='已确认年度版',
            rows=[], batch=batch)
        listing = self.client.get('/admin/workforce/personnelbudgetversion/')
        self.assertContains(listing, '已确认年度版')
        url = f'/admin/workforce/personnelbudgetversion/{version.pk}/change/'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.post(url, {'version': '覆写', '_save': '保存'}).status_code, 403)
        self.assertEqual(self.client.get('/admin/workforce/personnelbudgetversion/add/').status_code, 403)
        version.refresh_from_db()
        self.assertEqual(version.version, '已确认年度版')

    def test_personnel_list_uses_live_department_position_and_no_fabricated_number(self):
        roster, person = self.actual_roster()
        response = self.client.get('/admin/workforce/staffingmember/')
        self.assertContains(response, person.name)
        self.assertContains(response, '货品处理包装部')
        self.assertContains(response, '订单统筹事业部')
        self.assertContains(response, '包装主管')
        self.assertContains(response, '2026-11')
        self.assertNotContains(response, 'StaffingRoster object')
        person.position = '包装负责人'
        person.save(update_fields=['position'])
        response = self.client.get('/admin/workforce/staffingmember/')
        self.assertContains(response, '包装负责人')
        person.refresh_from_db()
        self.assertEqual(person.employee_number, '')

    def test_department_list_uses_confirmed_roster_directory(self):
        roster, _ = self.actual_roster()
        response = self.client.get('/admin/workforce/staffingdepartment/')
        self.assertContains(response, '货品处理包装部')
        self.assertContains(response, '订单统筹事业部')
        self.assertNotContains(response, '美洲业务组')
        self.assertEqual(self.client.get('/admin/workforce/staffingdepartment/add/').status_code, 403)
        roster.department.is_active = False
        roster.department.save(update_fields=['is_active'])
        response = self.client.get('/admin/workforce/staffingdepartment/')
        self.assertNotContains(response, '货品处理包装部')

    def test_actual_foundation_respects_model_permissions(self):
        self.actual_roster()
        staff = get_user_model().objects.create_user('roster-viewer', is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label='workforce', codename='view_staffingmember'))
        self.client.force_login(staff)
        response = self.client.get('/admin/')
        self.assertContains(response, '/admin/workforce/staffingmember/')
        self.assertNotContains(response, '/admin/workforce/staffingrequest/')
        self.assertNotContains(response, '/admin/auth/user/')
        self.assertEqual(self.client.get('/admin/workforce/staffingroster/').status_code, 403)
