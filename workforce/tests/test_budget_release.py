from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce import models as m
from workforce.staffing_people import department_directory


class BudgetReleaseTests(TestCase):
    url = '/budgets/release/?month=2026-12'

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('release-admin')
        self.client.force_login(self.admin)
        self.period = m.Period.objects.create(month=date(2026, 12, 1))
        self.team = m.RevenueUnit.objects.create(name='下达测试团队', is_team=True)
        self.group = m.StaffingDepartment.objects.create(name='测试小组', team=self.team, group='测试部门')
        self.batch = m.ImportBatch.objects.create(owner=self.admin, kind='personnel_budget', committed=True)
        self.groups = department_directory(self.admin, self.period)

    def budget(self, group, version, amount):
        return m.PersonnelBudgetVersion.objects.create(department_id=group, year=2026, version=version,
            rows=[{'年度合计': amount}], batch=self.batch)

    def test_initial_versions_are_frozen_once_and_recipient_sees_own_allocation(self):
        for group in self.groups:
            self.budget(group['id'], 'V1.0', '1000.50')
        self.budget(self.group.pk, 'V2', '2000.00')
        preview = self.client.get(self.url)
        self.assertEqual(preview.status_code, 200)
        token = preview.context['token']
        self.assertFalse(m.AnnualBudgetRelease.objects.exists())
        self.assertContains(self.client.post(self.url, {'token': token, 'basis': '  '}), '请填写批准依据')
        post = {'token': token, 'basis': '年初经营会议决议'}
        self.assertEqual(self.client.post(self.url, post).status_code, 302)
        self.client.post(self.url, dict(post, basis='重复提交'))
        release = m.AnnualBudgetRelease.objects.get()
        self.assertEqual(release.total, Decimal('1000.50') * len(self.groups))
        self.assertEqual((release.issued_by, release.basis), (self.admin, post['basis']))
        self.budget(self.group.pk, 'V1', '3000.00')
        self.assertEqual(next(r['amount'] for r in self.client.get(self.url).context['rows']
                              if r['id'] == self.group.pk), '1000.50')
        viewer = get_user_model().objects.create_user('release-viewer')
        m.RevenueTeamAccess.objects.create(user=viewer, team=self.team)
        self.client.force_login(viewer)
        page = self.client.get(self.url)
        self.assertEqual([r['id'] for r in page.context['rows']], [self.group.pk])
        self.assertNotContains(page, post['basis'])
        self.assertEqual(self.client.post(self.url, post).status_code, 403)

    def test_incomplete_or_changed_preview_must_be_reviewed(self):
        for group in self.groups:
            if group['id'] != self.group.pk:
                self.budget(group['id'], 'V1', '100')
        first = self.client.get(self.url)
        self.assertEqual(first.status_code, 200)
        post = dict(token=first.context['token'], basis='线下批准')
        self.assertContains(self.client.post(self.url, post), '待补年初预算')
        self.budget(self.group.pk, 'V1', '200')
        self.assertContains(self.client.post(self.url, post), '重新核对')
        self.assertFalse(m.AnnualBudgetRelease.objects.exists())
