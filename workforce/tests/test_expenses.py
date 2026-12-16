from decimal import Decimal
from datetime import date
import io

from django.test import TestCase, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import Workbook, load_workbook

from workforce import importing, models as m, reports
from workforce.services import commit_import
from workforce.tests.test_cost_ledger import CostLedgerTests


class ExpenseTests(TestCase):
    def setUp(self):
        CostLedgerTests.setUp(self)
        self.people = [self.employee]
        self.people += [m.Employee.objects.create(number=f'E0{i}', name=f'同事{i}') for i in [2, 3]]
        for employee in self.people:
            m.Assignment.objects.create(employee=employee, organization=self.org,
                period=self.period, position='交付', grade='L2')
        self.item = m.CostItem.objects.get(name='培训费')
        self.url = '/costs/expenses/?month=2026-11'

    def payload(self, **changes):
        return dict(reference='TR-001', occurred_on='2026-11-12', organization=self.org.pk,
            cost_item=self.item.pk, amount='3000', note='十一月培训', allocation_mode='equal',
            version='0', **{'shares-TOTAL_FORMS': '2', 'shares-INITIAL_FORMS': '0',
                'shares-0-organization': self.org.pk, 'shares-0-employee': self.people[0].pk,
                'shares-0-value': '', 'shares-1-organization': self.org.pk,
                'shares-1-employee': self.people[1].pk, 'shares-1-value': ''}) | changes

    def create(self, **changes):
        response = self.client.post(self.url, self.payload(**changes))
        self.assertEqual(response.status_code, 302, response.content.decode()[:500])
        return response.url

    def test_training_split_counts_once_and_keeps_category_and_detail(self):
        url = self.create()
        summary = reports.summary([self.org], self.period)
        self.assertEqual(summary['cost'], Decimal('3000'))
        self.assertEqual(summary['direct'], Decimal('3000'))
        self.assertEqual(summary['shared'], 0)
        self.assertEqual(summary['unallocated'], 0)
        self.assertEqual(list(m.CostLine.objects.order_by('employee_id').values_list('amount', flat=True)),
            [Decimal('1500'), Decimal('1500')])
        self.assertContains(self.client.get(url), 'TR-001')
        self.assertContains(self.client.get(url), '十一月培训')
        self.assertContains(self.client.get(url), 'value="2026-11-12"')
        detail = self.client.get('/costs/?month=2026-11&view=details')
        self.assertContains(detail, 'TR-001')
        self.assertContains(detail, '培训费')
        self.assertContains(self.client.get('/costs/export/?month=2026-11'), 'TR-001')
        self.assertContains(self.client.get(f'/people/{self.employee.pk}/?month=2026-11'), 'TR-001')

    def test_even_split_conserves_cents(self):
        self.create(amount='10', **{'shares-TOTAL_FORMS': '3',
            'shares-2-organization': self.org.pk, 'shares-2-employee': self.people[2].pk})
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('10'))
        self.assertEqual(sorted(m.CostLine.objects.values_list('amount', flat=True)),
            [Decimal('3.33'), Decimal('3.33'), Decimal('3.34')])

    def test_allocation_smaller_than_one_cent_per_object_is_rejected(self):
        response = self.client.post(self.url, self.payload(amount='0.01'))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(m.CostLine.objects.exists())

    def test_bulk_allocation_obeys_online_editing_limit(self):
        from django.core.exceptions import ValidationError
        from workforce.expenses import allocated_rows
        with self.assertRaisesMessage(ValidationError, '最多500个'):
            allocated_rows('equal', Decimal('1000'), [{}] * 501, self.period)

    def test_pending_then_allocate_retains_history_without_growing_total(self):
        url = self.create(allocation_mode='pending', **{'shares-TOTAL_FORMS': '0'})
        self.assertEqual(reports.summary([self.org], self.period)['unallocated'], Decimal('3000'))
        response = self.client.post(url, self.payload(version='1', note='确认参训名单'))
        self.assertEqual(response.status_code, 302, str(response.context['expense_form'].errors) if response.status_code == 400 else '')
        self.assertEqual(reports.summary([self.org], self.period)['cost'], Decimal('3000'))
        self.assertEqual(reports.summary([self.org], self.period)['unallocated'], 0)
        self.assertEqual(m.CostLine.objects.count(), 4)
        self.assertContains(self.client.get(url), '十一月培训')
        self.assertContains(self.client.get(url), '确认参训名单')
        response = self.client.post(url, self.payload(version='1', amount='4000'))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('3000'))

    def test_duplicate_reference_and_overallocation_cannot_add_cost(self):
        self.create()
        self.client.post(self.url, self.payload())
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('3000'))
        response = self.client.post(self.url, self.payload(reference='TR-002', allocation_mode='amount',
            **{'shares-0-value': '2000', 'shares-1-value': '2000'}))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(m.CostLine.objects.count(), 2)

    def test_partial_allocation_leaves_explicit_pending_balance(self):
        self.create(allocation_mode='amount', **{'shares-0-value': '1200', 'shares-1-value': '800'})
        summary = reports.summary([self.org], self.period)
        self.assertEqual(summary['cost'], Decimal('3000'))
        self.assertEqual(summary['unallocated'], Decimal('1000'))

    def test_closed_month_blocks_creation_and_edit(self):
        url = self.create()
        self.period.closed = True
        self.period.save()
        self.assertEqual(self.client.post(url, self.payload(version='1', amount='4000')).status_code, 400)
        self.assertEqual(self.client.post(self.url, self.payload(reference='TR-002')).status_code, 400)
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('3000'))

    @override_settings(SHARED_TEST_DATA=True)
    def test_salary_access_required_for_every_detail_and_write(self):
        url = self.create()
        m.Access.objects.filter(user=self.user).update(salary=False)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, self.payload(version='1')).status_code, 403)

    def test_unauthorized_allocation_and_other_month_employee_rejected_atomically(self):
        other = m.Organization.objects.create(code='HIDDEN', name='隐藏部门')
        response = self.client.post(self.url, self.payload(**{'shares-1-organization': other.pk}))
        self.assertEqual(response.status_code, 400)
        outsider = m.Employee.objects.create(number='NO-MONTH', name='没有月度归属')
        response = self.client.post(self.url, self.payload(**{'shares-1-employee': outsider.pk}))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(m.CostLine.objects.exists())

    def test_expense_form_supplies_only_department_choices_for_the_selected_month(self):
        department = m.StaffingDepartment.objects.create(name='支持部')
        m.Access.objects.create(user=self.user, organization=department.organization, salary=True)
        roster = m.StaffingRoster.objects.create(department=department, period=self.period,
            as_of=self.period.month, source='测试花名册')
        roster_employee = m.Employee.objects.create(number='ROSTER', name='花名册员工')
        m.StaffingMember.objects.create(roster=roster, employee=roster_employee, name=roster_employee.name)

        previous = m.Period.objects.create(month=date(2026, 10, 1))
        previous_employee = m.Employee.objects.create(number='PREVIOUS', name='上月员工')
        m.Assignment.objects.create(period=previous, organization=department.organization,
            employee=previous_employee, position='支持', grade='L2')
        hidden = m.Organization.objects.create(code='PRIVATE', name='未授权部门')
        m.Assignment.objects.create(period=self.period, organization=hidden, employee=previous_employee,
            position='支持', grade='L2')

        response = self.client.get(self.url)

        self.assertContains(response, 'id="expense-share-employees"')
        self.assertEqual(response.context['share_employee_ids'], {
            self.org.pk: [str(employee.pk) for employee in self.people],
            department.organization_id: [str(roster_employee.pk)],
        })

    def test_void_keeps_original_and_reversal_and_cannot_be_repeated(self):
        url = self.create()
        response = self.client.post(url, {'action': 'void', 'version': '1', 'reason': '重复付款已退回'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(reports.total(m.CostLine.objects.all()), 0)
        self.assertEqual(m.CostLine.objects.count(), 4)
        self.assertContains(self.client.get(url), '重复付款已退回')
        self.client.post(url, {'action': 'void', 'version': '2', 'reason': '再次点击'})
        self.assertEqual(m.CostLine.objects.count(), 4)

    def test_monthly_roundtrip_cannot_absorb_or_overwrite_supplemental_cost(self):
        CostLedgerTests.line(self, '100', '培训费')
        self.create()
        response = self.client.get('/imports/template/?kind=cost&month=2026-11')
        book = load_workbook(io.BytesIO(response.content))
        sheet = book['人工成本明细导入模板']
        cols = {cell.value: cell.column for cell in sheet[1]}
        employee_row = next(row[0].row for row in sheet.iter_rows(min_row=2)
            if sheet.cell(row[0].row, cols['工号']).value == 'E01')
        self.assertEqual(sheet.cell(employee_row, cols['培训费']).value, 100)
        self.assertNotIn('补充费用汇入 / 元', cols)
        sheet.cell(employee_row, cols['培训费'], 150)
        output = io.BytesIO()
        book.save(output)
        result = importing.preview_workbook(self.user, SimpleUploadedFile('月度.xlsx', output.getvalue()), 'cost', self.period)
        self.assertFalse(result['errors'])
        commit_import(self.user, result['batch_id'])
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('3150'))
        result = importing.preview_workbook(self.user, SimpleUploadedFile('月度.xlsx', output.getvalue()), 'cost', self.period)
        self.assertEqual(commit_import(self.user, result['batch_id']), 0)

    def test_unchanged_legacy_summary_is_accepted_and_history_uses_original_time(self):
        self.create()
        book = load_workbook(io.BytesIO(self.client.get('/imports/template/?kind=cost&month=2026-11').content))
        sheet = book['人工成本明细导入模板']
        headers = {cell.value: cell.column for cell in sheet[1]}
        column = sheet.max_column + 1
        sheet.cell(1, column, '补充费用汇入 / 元')
        for index in range(2, sheet.max_row + 1):
            sheet.cell(index, column, 1500 if sheet.cell(index, headers['工号']).value in ['E01', 'E02'] else 0)
        output = io.BytesIO()
        book.save(output)
        preview = importing.preview_workbook(self.user, SimpleUploadedFile('旧编辑表.xlsx', output.getvalue()), 'cost', self.period)
        self.assertFalse(preview['errors'])
        self.assertEqual(commit_import(self.user, preview['batch_id']), 0)
        self.create(reference='TR-002', amount='1000')
        response = self.client.get(f'/imports/?month=2026-11&batch={preview["batch_id"]}')
        self.assertFalse(response.context['ignored_summaries'])
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('4000'))

    def test_personal_contributions_roundtrip_do_not_increase_company_cost(self):
        CostLedgerTests.line(self, '10000')
        response = self.client.get('/imports/template/?kind=cost&month=2026-11')
        book = load_workbook(io.BytesIO(response.content))
        sheet = book['人工成本明细导入模板']
        cols = {cell.value: cell.column for cell in sheet[1]}
        self.assertIn('个人社保', cols)
        self.assertIn('个人公积金', cols)
        for name, value in [('个人社保', 800), ('单位社保', 1500), ('个人公积金', 500), ('单位公积金', 500)]:
            sheet.cell(2, cols[name], value)
        output = io.BytesIO()
        book.save(output)
        result = importing.preview_workbook(self.user, SimpleUploadedFile('月度.xlsx', output.getvalue()), 'cost', self.period)
        self.assertFalse(result['errors'])
        commit_import(self.user, result['batch_id'])
        self.assertEqual(reports.summary([self.org], self.period)['cost'], Decimal('12000'))
        self.assertEqual(reports.total(m.CostLine.objects.filter(employee=self.employee)), Decimal('12000'))
        self.assertContains(self.client.get(f'/people/{self.employee.pk}/?month=2026-11'), '个人社保')
        updated = load_workbook(io.BytesIO(self.client.get('/imports/template/?kind=cost&month=2026-11').content))
        new_sheet = updated['人工成本明细导入模板']
        self.assertEqual(new_sheet.cell(2, cols['个人社保']).value, 800)
        self.assertEqual(commit_import(self.user, importing.preview_workbook(self.user,
            SimpleUploadedFile('月度.xlsx', output.getvalue()), 'cost', self.period)['batch_id']), 0)

    def test_company_isolation_and_historical_scope_are_enforced(self):
        from workforce.company_scope import company_scope
        second = m.Company.objects.create(name='另一公司')
        m.CompanyMembership.objects.create(company=second, user=self.user)
        with company_scope(second.pk):
            foreign = m.Organization.objects.create(code='B', name='另一公司部门')
            m.Access.objects.create(user=self.user, organization=foreign, salary=True)
        response = self.client.post(self.url, self.payload(**{'shares-1-organization': foreign.pk}))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(m.CostLine.objects.exists())
        url = self.create()
        session = self.client.session
        session['company_id'] = second.pk
        session.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(self.url), 'TR-001')

    def test_percentage_and_department_allocations_preserve_amount(self):
        url = self.create(amount='100.01', allocation_mode='percent',
            **{'shares-0-value': '33.33', 'shares-1-value': '66.67', 'shares-1-employee': ''})
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('100.01'))
        self.assertEqual(reports.summary([self.org], self.period)['unallocated'], Decimal('66.68'))
        self.assertEqual(self.client.get(url).context['pending'], Decimal('66.68'))

    def test_social_insurance_download_merges_enterprise_parts_and_roundtrips(self):
        CostLedgerTests.line(self, '800', '养老保险（企业）')
        CostLedgerTests.line(self, '200', '医疗保险（企业）')
        response = self.client.get('/imports/template/?kind=cost&month=2026-11')
        book = load_workbook(io.BytesIO(response.content))
        sheet = book['人工成本明细导入模板']
        cols = {cell.value: cell.column for cell in sheet[1]}
        self.assertNotIn('养老保险（企业）', cols)
        self.assertEqual(sheet.cell(2, cols['单位社保']).value, 1000)
        output = io.BytesIO()
        book.save(output)
        result = importing.preview_workbook(self.user, SimpleUploadedFile('社保.xlsx', output.getvalue()), 'cost', self.period)
        self.assertEqual(commit_import(self.user, result['batch_id']), 0)
        sheet.cell(2, cols['单位社保'], 1200)
        output = io.BytesIO()
        book.save(output)
        result = importing.preview_workbook(self.user, SimpleUploadedFile('社保.xlsx', output.getvalue()), 'cost', self.period)
        commit_import(self.user, result['batch_id'])
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('1200'))

    def test_monthly_social_parts_rejected_before_and_after_total_adjustment(self):
        row = {'期间': '2026-11', '组织编码': 'A', '工号': 'E01', '姓名': self.employee.name,
            '科目编码': '2-01', '科目名称': '养老保险（企业）', '金额': '1000',
            '数据来源': '旧社保账单', '是否分摊': '否', '批次号': 'SOCIAL', '备注': '',
            '_row': 2, '_sheet': '人工成本明细导入模板'}
        for aggregate_exists in [False, True]:
            with self.subTest(aggregate_exists=aggregate_exists):
                if aggregate_exists:
                    CostLedgerTests.line(self, '1200', '单位社保')
                result = importing.validate_native(self.user, [row], 'cost', {})
                self.assertTrue(result[1])
                self.assertIn('单位社保', result[1][0]['message'])

    def test_untouched_employee_without_number_does_not_block_monthly_upload(self):
        unnamed = m.Employee.objects.create(name='待补工号员工')
        m.Assignment.objects.create(employee=unnamed, organization=self.org,
            period=self.period, position='交付', grade='L2')
        self.create(**{'shares-1-employee': unnamed.pk})
        book = load_workbook(io.BytesIO(self.client.get('/imports/template/?kind=cost&month=2026-11').content))
        sheet = book['人工成本明细导入模板']
        cols = {cell.value: cell.column for cell in sheet[1]}
        row = next(r[0].row for r in sheet.iter_rows(min_row=2) if sheet.cell(r[0].row, cols['工号']).value == 'E01')
        sheet.cell(row, cols['基本工资'], 100)
        output = io.BytesIO()
        book.save(output)
        result = importing.preview_workbook(self.user, SimpleUploadedFile('月度.xlsx', output.getvalue()), 'cost', self.period)
        self.assertFalse(result['errors'])
        commit_import(self.user, result['batch_id'])
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('3100'))

    def expense_workbook(self, invalid=False):
        book = Workbook()
        sheet = book.active
        sheet.title = '补充费用'
        sheet.append(['费用单号', '发生日期', '归属部门编码', '科目编码', '费用总额', '分配方式', '说明', '版本'])
        sheet.append(['BULK-01', '2026-11-15', 'A', '6-08', 20, '均分', '集体培训', 0])
        sheet.append(['BULK-02', '2026-11-16', 'A', '6-08', '无效' if invalid else 30, '待分摊', '待确认名单', 0])
        shares = book.create_sheet('分摊明细')
        shares.append(['费用单号', '部门编码', '工号', '金额或比例'])
        shares.append(['BULK-01', 'A', 'E01', None])
        shares.append(['BULK-01', 'A', 'E02', None])
        output = io.BytesIO()
        book.save(output)
        return output.getvalue()

    def test_supplemental_workbook_preview_commit_and_duplicate_skip(self):
        url = '/costs/expenses/upload/?month=2026-11'
        file = self.expense_workbook()
        preview = self.client.post(url, {'file': SimpleUploadedFile('费用.xlsx', file)})
        self.assertEqual(preview.status_code, 200)
        self.assertFalse(m.CostLine.objects.exists())
        batch = preview.context['batch']
        committed = self.client.post(url, {'action': 'commit', 'batch': batch.pk})
        self.assertEqual(committed.status_code, 302)
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('50'))
        again = self.client.post(url, {'file': SimpleUploadedFile('费用.xlsx', file)})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(self.client.post(url, {'action': 'commit', 'batch': again.context['batch'].pk}).status_code, 302)
        self.assertEqual(m.CostLine.objects.count(), 3)
        exported = self.client.get(url + '&download=1')
        self.assertEqual(exported.status_code, 200)
        book = load_workbook(io.BytesIO(exported.content))
        self.assertEqual(book['补充费用'].max_row, 3)
        self.assertEqual(book['分摊明细'].max_row, 3)

    def test_bad_supplemental_workbook_aborts_whole_upload(self):
        response = self.client.post('/costs/expenses/upload/?month=2026-11',
            {'file': SimpleUploadedFile('费用.xlsx', self.expense_workbook(invalid=True))})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(m.CostLine.objects.exists())

    def test_supplemental_preview_cannot_overwrite_later_online_edit(self):
        url = self.create()
        upload = '/costs/expenses/upload/?month=2026-11'
        book = load_workbook(io.BytesIO(self.client.get(upload + '&download=1').content))
        book['补充费用'].cell(2, 5, 3500)
        output = io.BytesIO()
        book.save(output)
        preview = self.client.post(upload, {'file': SimpleUploadedFile('编辑.xlsx', output.getvalue())})
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(self.client.post(url, self.payload(version='1', amount='4000')).status_code, 302)
        response = self.client.post(upload, {'action': 'commit', 'batch': preview.context['batch'].pk})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(reports.total(m.CostLine.objects.all()), Decimal('4000'))
