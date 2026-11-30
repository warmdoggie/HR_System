from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from workforce import planning_uploads as uploads
from workforce.models import ImportBatch, PersonnelBudgetVersion
from workforce.tests import test_planning_uploads


class UnifiedBudgetTests(TestCase):
    setUp = test_planning_uploads.PlanningUploadTests.setUp
    file = test_planning_uploads.PlanningUploadTests.file
    budget_row = test_planning_uploads.PlanningUploadTests.budget_row
    preview = test_planning_uploads.PlanningUploadTests.preview

    def mixed_row(self, **changes):
        return self.budget_row(**{
            '编制数': 10, '现有在编': 8, '月薪酬标准': '9000', '在编月实际薪酬合计': '76000',
            '职级薪酬中位值': '12000', '福利预算': '24000', '招聘预算': '6000', **changes})

    def test_existing_actual_and_new_median_form_one_budget(self):
        batch = self.preview('personnel_budget', [self.mixed_row()])
        self.assertEqual(batch.errors, [])
        self.assertEqual(batch.metadata['total'], '1572000.00')
        uploads.commit(self.user, batch.pk)
        record = PersonnelBudgetVersion.objects.get()
        self.assertEqual(record.rows[0]['新增编制'], '2')
        self.assertEqual(record.rows[0]['_base'], '1200000.00')
        for source in ['', '&source=simulation']:
            page = self.client.get('/budgets/?month=2026-11' + source)
            self.assertEqual(page.context['budget_dashboard']['total'], 157200000)
            self.assertNotContains(page, '成员预算测算')
        home = self.client.get('/?month=2026-11').context['operations']
        self.assertEqual(home['annual_budget'], Decimal('1572000'))

    def test_missing_salary_inputs_and_overstaffing_cannot_be_saved(self):
        for changes, label in [
            ({'在编月实际薪酬合计': ''}, '在编月实际薪酬合计'),
            ({'职级薪酬中位值': ''}, '职级薪酬中位值'),
            ({'编制数': 7}, '现有在编'),
            ({'现有在编': 0}, '在编月实际薪酬合计'),
        ]:
            with self.subTest(changes=changes):
                batch = self.preview('personnel_budget', [self.mixed_row(**changes)])
                self.assertTrue(batch.errors)
                self.assertIn(label, ' '.join(batch.errors))
                with self.assertRaises(ValidationError):
                    uploads.commit(self.user, batch.pk)
        self.assertFalse(PersonnelBudgetVersion.objects.exists())

    def test_only_existing_only_new_and_explicit_zero(self):
        for changes, expected in [
            ({'编制数': 8, '职级薪酬中位值': ''}, '1171920.00'),
            ({'现有在编': 0, '在编月实际薪酬合计': ''}, '1850400.00'),
            ({'编制数': 8, '在编月实际薪酬合计': '0', '职级薪酬中位值': ''}, '0.00'),
        ]:
            with self.subTest(changes=changes):
                batch = self.preview('personnel_budget', [self.mixed_row(
                    **{'福利预算': 0, '招聘预算': 0, **changes})])
                self.assertEqual(batch.errors, [])
                self.assertEqual(batch.metadata['total'], expected)

    def test_no_saved_budget_does_not_invent_salary_or_use_member_batches(self):
        ImportBatch.objects.create(owner=self.user, kind='member_budget', committed=True,
            rows=[{'成员编号': '1', '年度预算合计': '999999'}],
            metadata={'period_id': self.period.pk})
        response = self.client.get('/budgets/?month=2026-11&source=simulation')
        self.assertEqual(response.context['budget_dashboard']['total'], 0)
        self.assertIsNone(self.client.get('/?month=2026-11').context['operations']['annual_budget'])

    def test_retired_member_upload_cannot_write_another_budget(self):
        before = ImportBatch.objects.count()
        self.assertEqual(self.client.post('/budgets/simulation/?month=2026-11').status_code, 405)
        self.assertEqual(self.client.post('/budgets/?month=2026-11').status_code, 405)
        response = self.client.get('/budgets/simulation/?month=2026-11')
        self.assertRedirects(response, '/budgets/?month=2026-11')
        self.assertEqual(ImportBatch.objects.count(), before)

    def test_old_annual_entry_routes_to_unified_budget_and_cannot_commit(self):
        from workforce.services import commit_import
        self.assertEqual(self.client.get('/imports/?kind=annual&month=2026-11').status_code, 302)
        self.assertEqual(self.client.get(reverse('import_template') + '?kind=annual&month=2026-11').status_code, 302)
        batch = ImportBatch.objects.create(owner=self.user, kind='annual', rows=[],
            metadata={'period_id': self.period.pk, 'authorized_org_ids': []})
        with self.assertRaises(ValidationError):
            commit_import(self.user, batch.pk)
        self.assertEqual(self.client.post('/imports/', {'kind': 'annual'}).status_code, 405)

    def test_historical_standard_budget_is_read_only_and_never_recalculated(self):
        batch = ImportBatch.objects.create(owner=self.user, kind='personnel_budget', committed=True)
        old = {'岗位名称': '设计师', '职级': 'P2', '编制数': '3', '现有在编': '2',
            '月薪酬标准': '10000', '_base': '360000.00', '年度薪酬预算': '462600.00',
            '福利预算': '3000', '招聘预算': '2000', '年度合计': '467600.00'}
        record = PersonnelBudgetVersion.objects.create(department=self.department, year=2026,
            version='历史V1', rows=[old], batch=batch)
        page = self.client.get('/budgets/?month=2026-11')
        self.assertEqual(page.context['budget_dashboard']['total'], 46760000)
        self.assertContains(page, '历史统一月薪标准预算')
        record.refresh_from_db()
        self.assertEqual(record.rows, [old])
