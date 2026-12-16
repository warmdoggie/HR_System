"""Run with manage.py test workforce.tests.browser.staffing_group (requires Playwright)."""
from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from playwright.sync_api import sync_playwright

from workforce import models
from workforce.company_scope import company_scope


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class StaffingGroupBrowserTests(StaticLiveServerTestCase):
    def test_add_department_from_company_dashboard(self):
        company = models.Company.objects.create(name='测试公司')
        user = get_user_model().objects.create_superuser('staffing-browser', password=None)
        models.CompanyMembership.objects.get_or_create(user=user, company=company)
        with company_scope(company.pk):
            models.Period.objects.create(month=date(2026, 1, 1))
            team = models.RevenueUnit.objects.create(name='义乌 toB', is_team=True)
            models.StaffingDepartment.objects.create(name='北美拓展组', group='业务客户事业部', team=team)
        self.client.force_login(user)
        self.client.post('/companies/switch/', {'company': company.pk})
        cookie = self.client.cookies['sessionid'].value

        with sync_playwright() as driver:
            browser = driver.chromium.launch(channel='msedge')
            page = browser.new_page()
            page.context.add_cookies([{'name': 'sessionid', 'value': cookie, 'url': self.live_server_url}])
            page.goto(self.live_server_url + '/headcount/planning/?month=2026-01')
            page.get_by_role('button', name='添加部门/小组').click()
            dialog = page.get_by_role('dialog')
            dialog.get_by_label('所属部门/事业部').fill('新部门')
            dialog.get_by_label('部门/小组名称').fill('小猫组')
            with page.expect_response(lambda response: response.url.endswith('/headcount/people/')) as saved:
                dialog.get_by_role('button', name='保存').click()
            self.assertEqual(saved.value.status, 201)
            page.wait_for_url('**/headcount/planning/?**department=**')
            self.assertEqual(page.locator('#sd-division').input_value(), '新部门')
            register = page.get_by_role('button', name='登记第一位员工')
            register.wait_for(timeout=3000)
            self.assertIn('小猫组', page.locator('[data-first-person-guide]').inner_text())
            register.click()
            self.assertEqual(dialog.get_by_label('所属部门/小组').locator('option:checked').inner_text(), '小猫组')
            self.assertEqual(dialog.get_by_label('姓名', exact=True).input_value(), '')
            dialog.get_by_label('姓名', exact=True).fill('测试员工')
            with page.expect_navigation():
                dialog.get_by_role('button', name='保存').click()
            page.locator('#sd-people-pane').get_by_role('cell', name='测试员工', exact=True).wait_for()
            self.assertFalse(register.is_visible())
            page.get_by_role('link', name='批量登记现有部门和小组').click()
            for width in (1920, 390):
                page.set_viewport_size({'width': width, 'height': 850})
                card = page.locator('.directory-registration .card').bounding_box()
                button = page.get_by_role('button', name='上传并预览').bounding_box()
                self.assertLessEqual(card['width'], 520)
                self.assertAlmostEqual(card['x'] + card['width'] / 2, width / 2, delta=10)
                self.assertAlmostEqual(button['x'] + button['width'] / 2, width / 2, delta=10)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)
            page.get_by_label('部门和小组名单').set_input_files({
                'name': '组织名单.csv', 'mimeType': 'text/csv',
                'buffer': '团队,部门/事业部,业务组\n业务团队,调整后部门,小猫组'.encode('utf-8-sig'),
            })
            self.assertEqual(page.get_by_label('部门和小组名单').evaluate("input => input.files[0].name"), '组织名单.csv')
            drop_zone = page.locator('.directory-drop')
            def drop_file(name):
                transfer = page.evaluate_handle("""name => {
                    const data = new DataTransfer();
                    data.items.add(new File(['团队,部门/事业部,业务组\\n业务团队,调整后部门,小猫组'], name));
                    return data;
                }""", name)
                drop_zone.dispatch_event('dragover', {'dataTransfer': transfer})
                self.assertIn('is-dragging', drop_zone.get_attribute('class'))
                drop_zone.dispatch_event('drop', {'dataTransfer': transfer})
                transfer.dispose()
            drop_file('错误格式.txt')
            self.assertTrue(drop_zone.get_by_role('alert').is_visible())
            drop_file('拖入名单.csv')
            self.assertFalse(drop_zone.get_by_role('alert').is_visible())
            self.assertEqual(page.get_by_label('部门和小组名单').evaluate("input => input.files[0].name"), '拖入名单.csv')
            page.get_by_role('button', name='上传并预览').click()
            page.get_by_role('heading', name='登记预览 · 拖入名单.csv').wait_for()
            page.get_by_label('业务团队', exact=True).select_option(label='义乌 toB')
            page.get_by_role('button', name='核对小组归属').click()
            choice = page.get_by_role('combobox', name='小猫组的处理方式')
            self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)
            day = page.locator('[data-move-date] input')
            self.assertFalse(day.is_visible())
            choice.select_option(label='办理调整 · 义乌 toB / 新部门 → 义乌 toB / 调整后部门')
            self.assertTrue(day.is_visible())
            day.fill('2026-01-31')
            page.get_by_role('button', name='确认登记').click()
            page.get_by_role('link', name='查看编制目录').wait_for()
            browser.close()

        with company_scope(company.pk):
            group = models.StaffingDepartment.objects.get(name='小猫组')
            self.assertEqual((group.team, group.group), (team, '调整后部门'))
            self.assertTrue(models.StaffingMember.objects.filter(roster__department=group, name='测试员工').exists())
