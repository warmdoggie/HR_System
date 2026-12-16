from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Audit, Period, StaffingDepartment, StaffingRequest, StaffingRoster


@patch('django.utils.timezone.localdate', return_value=date(2026, 12, 14))
class OperatingMonthTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('month-admin', password=None)
        self.client.force_login(self.admin)
        self.previous = Period.objects.create(month=date(2026, 11, 1))

    def test_missing_month_keeps_history_without_an_empty_application_form(self, clock):
        page = self.client.get('/hiring/?month=2026-11&new=1&kind=headcount_increase')
        self.assertEqual(page.context['period'], self.previous)
        self.assertNotContains(page, 'data-hiring-new')
        self.assertNotContains(page, '2026-12-14')
        self.assertNotContains(page, '办理招聘和到岗前')
        self.assertNotContains(page, '切换范围')
        self.assertContains(page, '建立 2026-12', count=1)
        header = page.content.decode().split('<header class="hiring-heading">')[1].split('</header>')[0]
        self.assertNotIn('/periods/current/', header)
        self.assertContains(page, '/periods/current/')
        self.assertEqual(Period.objects.count(), 1)
        response = self.client.post('/hiring/', {'action': 'create', 'period': self.previous.pk})
        self.assertContains(response, '2026-12', status_code=400)
        self.assertFalse(StaffingRequest.objects.exists())

    def test_admin_can_open_this_month_once_and_continue_adjustment(self, clock):
        url = '/periods/current/?view=adjustments&new=1&kind=headcount_increase'
        for _ in range(2):
            page = self.client.post(url, {'section': 'hiring', 'month': '2026-12'}, follow=True)
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.context['period'].month, date(2026, 12, 1))
            self.assertContains(page, 'data-hiring-new')
            self.assertTrue(page.context['adjustment_form'])
        self.assertEqual(Period.objects.count(), 2)
        self.assertEqual(Audit.objects.filter(action='建立经营月份', user=self.admin).count(), 1)
        self.assertFalse(StaffingRoster.objects.exists())

    def test_month_creation_rejects_stale_pages_and_unauthorized_users(self, clock):
        url = '/periods/current/'
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {'section': 'overview', 'month': '2027-01'}).status_code, 400)
        self.client.force_login(get_user_model().objects.create_user('month-user'))
        page = self.client.get('/hiring/?new=1')
        self.assertNotContains(page, url)
        self.assertContains(page, '联系管理员')
        self.assertEqual(self.client.post(url, {'section': 'hiring', 'month': '2026-12'}).status_code, 403)
        self.assertEqual(Period.objects.count(), 1)

    def test_closed_current_month_stays_closed(self, clock):
        current = Period.objects.create(month=date(2026, 12, 1), closed=True)
        page = self.client.get('/hiring/?month=2026-11&new=1')
        self.assertNotContains(page, 'data-hiring-new')
        self.assertNotContains(page, '/periods/current/')
        self.assertContains(page, '2026-12 已关账')
        self.client.post('/periods/current/', {'section': 'hiring', 'month': '2026-12'})
        current.refresh_from_db()
        self.assertTrue(current.closed)

    def test_future_budget_month_does_not_displace_operating_month(self, clock):
        future = Period.objects.create(month=date(2027, 1, 1))
        self.assertEqual(self.client.get('/').context['period'], self.previous)
        current = Period.objects.create(month=date(2026, 12, 1))
        for path in ['/', '/organization/', '/movements/']:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).context['period'], current)
                self.assertEqual(self.client.get(path, {'month': '2027-01'}).context['period'], future)
        page = self.client.get('/hiring/?month=2026-11')
        self.assertNotContains(page, '切回本月')
        self.assertNotContains(page, 'hiring-month')
        self.assertEqual(page.context['period'], current)

    def test_no_month_needed_to_browse_requests(self, clock):
        page = self.client.get('/hiring/?month=2026-12')
        self.assertContains(page, '人员需求记录')
        self.assertNotContains(page, '/periods/current/')
        self.assertNotContains(page, '2026-12 未建立')

    def test_approval_from_a_previous_month_needs_fresh_confirmation(self, clock):
        Period.objects.create(month=date(2026, 12, 1))
        request = StaffingRequest.objects.create(kind='headcount_increase', period=self.previous,
            department=StaffingDepartment.objects.get(name='美洲业务组'), position='业务员', count=1,
            created_by=get_user_model().objects.create_user('applicant'), approver=self.admin)
        page = self.client.post('/hiring/', dict(action='approve', request=request.pk,
            processing_month='2026-11', review_reason='同意调整', group_before=2, position_before=2))
        self.assertEqual(page.status_code, 400)
        request.refresh_from_db()
        self.assertEqual(request.status, 'pending')
        self.assertContains(page, 'name="processing_month" value="2026-12"', status_code=400)
