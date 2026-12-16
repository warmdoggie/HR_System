import io
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import load_workbook

from workforce import importing, models
from workforce.services import commit_import
from workforce.tests.test_cost_ledger import CostLedgerTests


class CostWorkbookTests(TestCase):
    line = CostLedgerTests.line

    def setUp(self):
        CostLedgerTests.setUp(self)
        models.Assignment.objects.create(employee=self.employee, organization=self.org,
            period=self.period, position='交付', grade='L2')
        self.line('17600')
        self.line('4400', '绩效工资')
        self.line('100', '共享费用', kind='shared')

    def download(self):
        response = self.client.get('/imports/template/',
            {'kind': 'cost', 'month': '2026-11', 'org': self.org.pk})
        self.assertEqual(response.status_code, 200)
        book = load_workbook(io.BytesIO(response.content))
        sheet = book['人工成本明细导入模板']
        headers = [cell.value for cell in sheet[1]]
        self.assertIn('基本工资', headers)
        return book, sheet, {name: index + 1 for index, name in enumerate(headers)}

    def preview(self, book):
        output = io.BytesIO()
        book.save(output)
        return importing.preview_workbook(self.user,
            SimpleUploadedFile('人员成本.xlsx', output.getvalue()), 'cost', self.period)

    def test_download_prefills_one_person_row_and_limits_department(self):
        hidden = models.Organization.objects.create(code='OTHER', name='其他部')
        models.Access.objects.create(user=self.user, organization=hidden, salary=True)
        self.line('999', organization=hidden)
        book, sheet, cols = self.download()
        self.assertEqual(sheet.max_row, 2)
        self.assertEqual(sheet.cell(2, cols['基本工资']).value, 17600)
        self.assertEqual(sheet.cell(2, cols['绩效工资']).value, 4400)
        self.assertEqual(sheet.cell(2, cols['共享费用']).value, 100)
        self.assertEqual(sheet.cell(2, cols['工号']).value, 'E01')
        self.assertNotIn('科目编码', cols)
        self.assertNotIn('是否分摊', cols)

    def test_payroll_workbook_round_trips_dated_balances_and_rejects_monthly_overlap(self):
        book, sheet, cols = self.download()
        second_date = date(2026, 11, 20)
        for index, day, amount in ((3, date(2026, 11, 10), 180), (4, second_date, 240)):
            for field in ('期间', '组织编码', '组织名称', '工号', '姓名', '数据来源', '批次号'):
                sheet.cell(index, cols[field], sheet.cell(2, cols[field]).value)
            sheet.cell(index, cols['发生日期'], day)
            sheet.cell(index, cols['福利'], amount)
        self.assertEqual(commit_import(self.user, self.preview(book)['batch_id']), 2)
        self.assertEqual(commit_import(self.user, self.preview(book)['batch_id']), 0)
        self.assertEqual(list(models.CostLine.objects.filter(item='福利')
            .order_by('occurred_on').values_list('occurred_on', 'amount')), [(date(2026, 11, 10), 180), (second_date, 240)])
        corrected, roundtrip, fields = self.download()
        self.assertEqual(roundtrip.max_row, 4)
        roundtrip.cell(4, fields['福利'], 260)
        self.assertEqual(commit_import(self.user, self.preview(corrected)['batch_id']), 1)
        self.assertEqual(models.CostLine.objects.filter(item='福利', occurred_on=second_date).last().amount, 20)
        sheet.cell(3, cols['基本工资'], 100)
        self.assertIn('月度余额', self.preview(book)['errors'][0]['message'])

    def test_download_marks_fillable_payroll_and_reference_columns(self):
        book, sheet, columns = self.download()
        for label in ('发生日期', '基本工资'):
            self.assertEqual(sheet.cell(2, columns[label]).fill.fgColor.rgb[-6:], 'C4DFFF')
            self.assertEqual(sheet.cell(1, columns[label]).number_format, 'General')
            self.assertEqual(sheet.cell(1, columns[label]).fill.fgColor.rgb[-6:], 'DFEDFC')
        for label in ('工号', '本表企业成本合计 / 元'):
            self.assertEqual(sheet.cell(2, columns[label]).fill.fgColor.rgb[-6:], 'E4E7EC')
        self.assertEqual(sheet.cell(1, columns['工号']).number_format, 'General')
        total_header = sheet.cell(1, columns['本表企业成本合计 / 元'])
        self.assertEqual(total_header.number_format, 'General')
        self.assertEqual(total_header.fill.fgColor.rgb[-6:], 'F2F4F7')
        for title in ('组织目录', '科目目录'):
            self.assertIn('无需填写', book[title]['A1'].value)

    def test_payroll_workbook_rejects_dates_outside_the_posting_month(self):
        book, sheet, cols = self.download()
        sheet.cell(2, cols['发生日期'], date(2026, 12, 1))
        self.assertIn('归属月份', self.preview(book)['errors'][0]['message'])

    def test_edit_multiple_columns_commits_correct_deltas_and_reimport_is_noop(self):
        book, sheet, cols = self.download()
        sheet.cell(2, cols['基本工资'], 18000)
        sheet.cell(2, cols['绩效工资'], 4500)
        sheet.cell(2, cols['备注'], '核对工资')
        result = self.preview(book)
        self.assertFalse(result['errors'])
        self.assertEqual(result['updates'], 2)
        self.assertEqual(commit_import(self.user, result['batch_id']), 2)
        response = self.client.get('/costs/?month=2026-11')
        row = list(response.context['lines'])[0]
        self.assertEqual(row['total'], Decimal('22600'))
        self.assertEqual(row['amounts']['基本工资'], Decimal('18000'))
        self.assertEqual(row['amounts']['绩效工资'], Decimal('4500'))
        self.assertEqual(commit_import(self.user, self.preview(book)['batch_id']), 0)
        self.assertEqual(models.CostLine.objects.count(), 5)

    def test_blank_does_not_clear_and_zero_requires_reason(self):
        book, sheet, cols = self.download()
        sheet.cell(2, cols['绩效工资']).value = None
        sheet.cell(2, cols['基本工资'], 0)
        sheet.cell(2, cols['备注']).value = None
        result = self.preview(book)
        self.assertTrue(result['errors'])
        sheet.cell(2, cols['备注'], '撤销误报基本工资')
        result = self.preview(book)
        self.assertFalse(result['errors'])
        commit_import(self.user, result['batch_id'])
        row = list(self.client.get('/costs/?month=2026-11').context['lines'])[0]
        self.assertEqual(row['amounts']['基本工资'], Decimal('0'))
        self.assertEqual(row['amounts']['绩效工资'], Decimal('4400'))

    def test_stale_preview_checks_each_subject_on_same_excel_row(self):
        book, sheet, cols = self.download()
        sheet.cell(2, cols['基本工资'], 18000)
        sheet.cell(2, cols['备注'], '更正')
        result = self.preview(book)
        self.assertFalse(result['errors'])
        self.line('50', '基本工资')
        with self.assertRaisesMessage(ValidationError, '预览后数据已变化'):
            commit_import(self.user, result['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 4)

    def test_unknown_column_is_rejected_instead_of_ignored(self):
        book, sheet, cols = self.download()
        sheet.cell(1, cols['基本工资'], '基本工姿')
        with self.assertRaises(ValidationError):
            self.preview(book)

    def test_uploaded_wide_row_has_separate_preview_decisions_and_can_be_confirmed(self):
        book, sheet, cols = self.download()
        sheet.cell(2, cols['基本工资'], 18000)
        sheet.cell(2, cols['绩效工资'], 4500)
        stream = io.BytesIO()
        book.save(stream)
        response = self.client.post('/imports/?month=2026-11', {'kind': 'cost',
            'file': SimpleUploadedFile('人员成本.xlsx', stream.getvalue())})
        self.assertEqual(response.status_code, 302)
        preview = self.client.get(response.url)
        self.assertEqual(preview.status_code, 200)
        decisions = {row['cells'][5]: row['decision'] for row in preview.context['preview_rows']}
        self.assertEqual(Decimal(decisions['基本工资']['delta']), Decimal('400'))
        self.assertEqual(Decimal(decisions['绩效工资']['delta']), Decimal('100'))
        self.assertEqual(decisions['共享费用']['status'], 'duplicate')
        batch = preview.context['batch']
        response = self.client.post('/imports/?month=2026-11',
            {'kind': 'cost', 'action': 'commit', 'batch': batch.pk})
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertTrue(batch.committed)

    def test_invalid_amount_aborts_whole_row_and_closed_period_rejects_import(self):
        book, sheet, cols = self.download()
        sheet.cell(2, cols['基本工资'], 18000)
        sheet.cell(2, cols['绩效工资'], '金额有误')
        result = self.preview(book)
        self.assertTrue(result['errors'])
        with self.assertRaises(ValidationError):
            commit_import(self.user, result['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 3)
        sheet.cell(2, cols['绩效工资'], 4400)
        self.period.closed = True
        self.period.save()
        self.assertTrue(self.preview(book)['errors'])

    def test_unallocated_shared_cost_roundtrip_does_not_duplicate(self):
        models.Employee.objects.create(number='', name='尚未登记工号')
        self.line('80', '共享费用', employee=None, kind='shared')
        book, sheet, cols = self.download()
        self.assertEqual(sheet.max_row, 3)
        result = self.preview(book)
        self.assertFalse(result['errors'])
        self.assertEqual(commit_import(self.user, result['batch_id']), 0)

    def test_missing_employee_number_is_not_reassigned_to_unallocated_cost(self):
        self.employee.number = None
        self.employee.save()
        book, sheet, cols = self.download()
        with self.assertRaisesMessage(ValidationError, '缺少工号'):
            self.preview(book)

    def test_editable_download_has_no_supplemental_summary_input(self):
        book, sheet, cols = self.download()
        self.assertNotIn('补充费用汇入 / 元', cols)
        self.assertIn('本表企业成本合计 / 元', cols)

    def test_changed_legacy_summary_blocks_whole_batch_including_valid_salary_edit(self):
        book, sheet, cols = self.download()
        summary_column = cols.get('补充费用汇入 / 元', sheet.max_column + 1)
        sheet.cell(1, summary_column, '补充费用汇入 / 元')
        sheet.cell(2, summary_column, 1221)
        sheet.cell(2, cols['基本工资'], 18000)
        result = self.preview(book)
        self.assertTrue(result['errors'])
        self.assertEqual(result['errors'][0]['row'], 2)
        self.assertIn('1221', result['errors'][0]['message'])
        with self.assertRaises(ValidationError):
            commit_import(self.user, result['batch_id'])
        self.assertEqual(models.CostLine.objects.count(), 3)
        self.assertEqual(models.Expense.objects.count(), 0)

    def test_summary_only_legacy_row_cannot_be_silently_dropped(self):
        book, sheet, cols = self.download()
        if '补充费用汇入 / 元' not in cols:
            sheet.cell(1, sheet.max_column + 1, '补充费用汇入 / 元')
        columns = {cell.value: cell.column for cell in sheet[1]}
        for name in ['基本工资', '绩效工资', '共享费用']:
            sheet.cell(2, cols[name]).value = None
        sheet.cell(2, columns['补充费用汇入 / 元'], 1221)
        result = self.preview(book)
        self.assertTrue(result['errors'])
        self.assertIn('补充费用', result['errors'][0]['message'])
        self.assertFalse(models.ImportBatch.objects.get(pk=result['batch_id']).committed)

    def test_unchanged_legacy_summary_remains_compatible_and_noop_has_honest_status(self):
        book, sheet, cols = self.download()
        summary_column = cols.get('补充费用汇入 / 元', sheet.max_column + 1)
        sheet.cell(1, summary_column, '补充费用汇入 / 元')
        sheet.cell(2, summary_column, 0)
        result = self.preview(book)
        self.assertFalse(result['errors'])
        preview = self.client.get(f'/imports/?month=2026-11&batch={result["batch_id"]}')
        self.assertContains(preview, '无需入账')
        self.assertNotContains(preview, '>确认入账</button>')
        self.assertEqual(commit_import(self.user, result['batch_id']), 0)
        completed = self.client.get(f'/imports/?month=2026-11&batch={result["batch_id"]}')
        self.assertContains(completed, '无金额变动')
        self.assertNotContains(completed, '>已入账</span>')

    def test_preexisting_preview_rechecks_summary_before_commit(self):
        book, sheet, cols = self.download()
        result = self.preview(book)
        batch = models.ImportBatch.objects.get(pk=result['batch_id'])
        batch.rows[0]['补充费用汇入 / 元'] = '1221'
        batch.save(update_fields=['rows'])
        response = self.client.get(f'/imports/?month=2026-11&batch={batch.pk}')
        self.assertTrue(response.context['errors'])
        self.assertNotContains(response, '>确认入账</button>')
        with self.assertRaisesMessage(ValidationError, '补充费用'):
            commit_import(self.user, batch.pk)
        self.assertEqual(models.CostLine.objects.count(), 3)

    def test_old_committed_batch_discloses_ignored_summary_amount(self):
        book, sheet, cols = self.download()
        result = self.preview(book)
        batch = models.ImportBatch.objects.get(pk=result['batch_id'])
        batch.committed = True
        for row in batch.rows:
            row['补充费用汇入 / 元'] = '1221'
        batch.save(update_fields=['rows', 'committed'])
        response = self.client.get(f'/imports/?month=2026-11&batch={batch.pk}')
        self.assertContains(response, '汇总列未用于入账')
        self.assertContains(response, '1221.00')
        self.assertEqual(len(response.context['ignored_summaries']), 1)
        self.assertEqual(models.CostLine.objects.count(), 3)
