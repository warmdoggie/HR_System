import re
from datetime import date
from html import unescape

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Period


class EmptyPlanningMonthTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('empty-month-owner', password=None)
        self.client.force_login(self.owner)
        self.assertFalse(Period.objects.exists())

    def test_import_buttons_without_month_open_empty_state_and_return_to_module(self):
        for path, kind in [('/targets/', 'revenue_goals'), ('/budgets/', 'staffing_budget'),
                           ('/headcount/planning/', 'staffing_budget'), ('/imports/?kind=people', 'staffing_budget')]:
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                link = re.search(r'href="([^"]*/planning-upload/' + kind + r'/[^"]*)"', page.content.decode())
                self.assertIsNotNone(link)
                destination = unescape(link.group(1))
                self.assertNotIn('month=None', destination)
                upload = self.client.get(destination)
                self.assertContains(upload, '请先建立经营月份')
                self.assertContains(upload, '/admin/workforce/period/add/')
                back = re.search(r'class="pu-back" href="([^"]+)"', upload.content.decode())
                self.assertIsNotNone(back)
                self.assertEqual(self.client.get(unescape(back.group(1))).status_code, 200)
        self.assertFalse(Period.objects.exists())

    def test_old_none_month_links_redirect_without_losing_source(self):
        response = self.client.get('/planning-upload/staffing_budget/?month=None&source=headcount&division=visual')
        self.assertRedirects(response, '/planning-upload/staffing_budget/?source=headcount&division=visual')
        response = self.client.get('/planning-upload/revenue_goals/?month=None')
        self.assertRedirects(response, '/planning-upload/revenue_goals/')
        self.assertFalse(Period.objects.exists())

    def test_invalid_months_and_posts_are_not_silently_assigned_to_another_month(self):
        Period.objects.create(month=date(2026, 11, 1))
        for month in ['bad', '2026-13']:
            self.assertEqual(self.client.get('/planning-upload/revenue_goals/', {'month': month}).status_code, 400)
        self.assertEqual(self.client.post('/planning-upload/revenue_goals/?month=None', {}).status_code, 400)
        self.assertEqual(Period.objects.count(), 1)

    def test_established_month_is_kept_when_opening_goal_import(self):
        period = Period.objects.create(month=date(2026, 11, 1))
        page = self.client.get('/targets/?month=2026-11')
        link = re.search(r'href="([^"]*/planning-upload/revenue_goals/[^"]*)"', page.content.decode())
        upload = self.client.get(unescape(link.group(1)))
        self.assertEqual(upload.context['period'], period)
        self.assertContains(upload, '下载经营目标模板')

    def test_member_without_month_permission_gets_guidance_without_admin_link(self):
        member = get_user_model().objects.create_user('empty-month-member')
        self.client.force_login(member)
        page = self.client.get('/planning-upload/revenue_goals/')
        self.assertContains(page, '请联系管理员建立经营月份')
        self.assertNotContains(page, '/admin/workforce/period/add/')
        self.assertFalse(Period.objects.exists())
