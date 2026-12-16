from datetime import date
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from workforce import models as m


class MainNavigation(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.in_main_nav = False
        self.link = None
        self.links = {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'nav':
            self.in_main_nav = attrs.get('aria-label') == '主导航'
        if tag == 'a' and self.in_main_nav:
            self.link = attrs['href']
            self.links[self.link] = ''

    def handle_data(self, data):
        if self.link:
            self.links[self.link] += data.strip()

    def handle_endtag(self, tag):
        if tag == 'a':
            self.link = None
        if tag == 'nav':
            self.in_main_nav = False


class WorkspaceNavigationTests(TestCase):
    def test_main_links_are_labeled_and_keep_the_operating_scope(self):
        user = get_user_model().objects.create_superuser('workspace-admin', password=None)
        self.client.force_login(user)
        period = m.Period.objects.create(month=date(2026, 11, 1))
        org = m.Organization.objects.create(code='NAV', name='导航测试组')
        scope = f'?month={period}&org={org.pk}'
        response = self.client.get(reverse('overview') + scope)

        self.assertEqual(MainNavigation(response).links, {
            reverse('overview') + scope: '概览',
            '/organization/' + scope: '组织与人员',
            reverse('budgets') + scope: '预算与费用',
            reverse('analysis') + scope: '经营分析',
        })
        self.assertContains(response, 'aria-label="管理工具"')

    def test_overview_links_to_missing_approval_for_the_selected_group(self):
        user = get_user_model().objects.create_superuser('task-admin', password=None)
        self.client.force_login(user)
        period = m.Period.objects.create(month=date(2026, 11, 1))
        department = m.StaffingDepartment.objects.create(name='待核定测试组')
        m.StaffingRoster.objects.create(department=department, period=period, as_of=period.month,
                                      people_initialized=True)

        response = self.client.get(reverse('overview'), {'month': str(period), 'org': department.organization_id})

        self.assertContains(response, 'aria-labelledby="overview-tasks-title"')
        self.assertContains(response,
            f'{reverse("staffing_planning")}?month={period}&amp;org={department.organization_id}'
            f'&amp;department={department.pk}')
        self.assertNotContains(response, 'id="overview-organization-data"')


    def test_recruitment_uses_the_organization_selected_in_overview(self):
        user = get_user_model().objects.create_superuser('scope-admin', password=None)
        self.client.force_login(user)
        period = m.Period.objects.create(month=date(2026, 11, 1))
        selected = m.StaffingDepartment.objects.create(name='当前招聘组')
        other = m.StaffingDepartment.objects.create(name='其他招聘组')
        for group in [selected, other]:
            m.StaffingRequest.objects.create(department=group, period=period, kind='recruitment',
                position=group.name + '岗位', count=1, reason='补员', status='pending', created_by=user)

        response = self.client.get(reverse('hiring'), {'month': str(period), 'org': selected.organization_id})

        self.assertEqual([row.department_id for row in response.context['applications']], [selected.pk])
        self.assertEqual(response.context['selected_department'], str(selected.pk))
        self.assertContains(response, f'org={selected.organization_id}&amp;view=execution')
        self.assertContains(response, f'<input type="hidden" name="org" value="{selected.organization_id}">', html=True)
