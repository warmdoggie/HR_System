import io
import re
from html import unescape
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook, load_workbook

from workforce import planning_uploads as uploads
from workforce.models import (ImportBatch, Period, PersonnelBudgetVersion, RevenueTeamAccess,
                              RevenueUnit, StaffingApproval, StaffingDepartment, StaffingMeasurement)


SHEETS = {'staffing_inputs': '编制测算参数', 'staffing_approved': '核定编制', 'personnel_budget': '人员预算'}


class PlanningBundleTests(TestCase):
    def test_cost_and_planning_download_links_produce_distinct_named_templates(self):
        response = self.client.get('/imports/?month=2026-11&kind=cost')
        self.assertContains(response, '下载人员成本编辑表')
        self.assertNotContains(response, '下载当前类型模板')
        href = unescape(re.search(r'href="([^"]+)">下载人员成本编辑表', response.content.decode()).group(1))
        cost = load_workbook(io.BytesIO(self.client.get(href).content))
        self.assertIn('人工成本明细导入模板', cost.sheetnames)
        self.assertNotIn('人员预算', cost.sheetnames)
        response = self.client.get('/planning-upload/staffing_budget/?month=2026-11&source=imports&return_kind=cost')
        self.assertContains(response, '下载编制与年度预算模板')
        self.assertIn('kind=cost', response.context['upload_return_url'])
        self.assertIn('return_kind=cost', response.context['upload_query'])
        download = self.client.get('/planning-upload/staffing_budget/' + response.context['upload_query'] + '&download=1')
        plan = load_workbook(io.BytesIO(download.content))
        self.assertTrue(set(SHEETS.values()).issubset(plan.sheetnames))
        self.assertNotIn('人工成本明细导入模板', plan.sheetnames)

    def setUp(self):
        self.user = get_user_model().objects.create_superuser('bundle-admin', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.team = RevenueUnit.objects.create(name='编制预算团队', is_team=True)
        self.department = StaffingDepartment.objects.create(name='包装组', team=self.team, group='视觉设计部')

    def file(self, *, invalid=False, only=None):
        rows = {
            'staffing_inputs': {'测算方法': '比例法', '业务人数': 20, '支撑比例（%）': 10, '依据': '业务测算'},
            'staffing_approved': {'核定编制数': 3, '依据': '核定依据'},
            'personnel_budget': {'岗位名称': '设计师', '职级': 'L2', '编制数': 3, '现有在编': 2,
                '在编月实际薪酬合计': 20000, '职级薪酬中位值': -100 if invalid else 10000, '社保公积金费率': .285, '福利预算': 3000, '招聘预算': 2000},
        }
        book = Workbook()
        book.remove(book.active)
        for kind, title in SHEETS.items():
            sheet = book.create_sheet(title)
            headers = ['团队', '部门/事业部', '业务组'] + [key for key in uploads.HEADERS[kind]
                if key not in ['业务组编号', '组织名称']] + ['业务组编号']
            sheet.append(headers)
            if only and kind != only:
                continue
            row = {'团队': self.team.name, '部门/事业部': self.department.group, '业务组': self.department.name,
                   '业务组编号': str(self.department.pk), **rows[kind]}
            sheet.append([row.get(key, '') for key in headers])
        output = io.BytesIO()
        book.save(output)
        return SimpleUploadedFile('编制与预算.xlsx', output.getvalue())

    def preview(self, **kwargs):
        return uploads.preview(self.user, self.file(**kwargs), 'staffing_budget', self.period, 'V1')

    def test_download_one_workbook_contains_all_three_sheets_and_separate_goal_template(self):
        response = self.client.get('/planning-upload/staffing_budget/?month=2026-11&download=1')
        self.assertEqual(response.status_code, 200)
        book = load_workbook(io.BytesIO(response.content))
        self.assertEqual(book.sheetnames, ['说明', '编制测算参数', '核定编制', '人员预算', '目录'])
        for title in SHEETS.values():
            headers = [cell.value for cell in book[title][1]]
            self.assertEqual(headers[:3], ['团队', '部门/事业部', '业务组'])
            self.assertEqual(headers[-1], '业务组编号')
            self.assertNotIn('营收目标', headers)
        goals = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'revenue_goals', self.period)))
        self.assertTrue(all(title not in goals.sheetnames for title in SHEETS.values()))

    def test_download_marks_directories_and_calculated_budget_columns_as_reference(self):
        for kind in ('staffing_budget', 'revenue_goals'):
            with self.subTest(kind=kind):
                book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, kind, self.period)))
                catalog = book['目录']
                self.assertIn('无需填写', catalog['A1'].value)
                self.assertEqual(catalog.freeze_panes, 'A3')
                self.assertEqual(catalog['A3'].fill.fgColor.rgb[-6:], 'E4E7EC')
                sheet = book['人员预算'] if kind == 'staffing_budget' else book.worksheets[1]
                columns = {cell.value: cell.column for cell in sheet[1]}
                editable = '在编月实际薪酬合计' if kind == 'staffing_budget' else '营收目标'
                reference = '年度合计' if kind == 'staffing_budget' else '目标单元编号'
                self.assertEqual(sheet.cell(2, columns[editable]).fill.fgColor.rgb[-6:], 'C4DFFF')
                self.assertEqual(sheet.cell(2, columns[reference]).fill.fgColor.rgb[-6:], 'E4E7EC')
                for label, color in ((editable, 'DFEDFC'), (reference, 'F2F4F7')):
                    header = sheet.cell(1, columns[label])
                    self.assertEqual(header.number_format, 'General')
                    self.assertEqual(header.fill.fgColor.rgb[-6:], color)

    def test_one_preview_and_atomic_confirmation_updates_three_modules(self):
        batch = self.preview()
        self.assertFalse(batch.errors)
        self.assertEqual(set(batch.metadata['parts']), set(SHEETS))
        self.assertEqual(ImportBatch.objects.count(), 1)
        self.assertFalse(StaffingMeasurement.objects.exists())
        self.assertFalse(StaffingApproval.objects.filter(department=self.department).exists())
        self.assertFalse(PersonnelBudgetVersion.objects.exists())
        uploads.commit(self.user, batch.pk)
        self.assertTrue(StaffingMeasurement.objects.filter(department=self.department).exists())
        self.assertEqual(StaffingApproval.objects.get(department=self.department).headcount, 3)
        self.assertEqual(PersonnelBudgetVersion.objects.get().rows[0]['年度合计'], '467600.00')
        count = ImportBatch.objects.count()
        uploads.commit(self.user, batch.pk)
        self.assertEqual(ImportBatch.objects.count(), count)
        page = self.client.get(f'/planning-upload/staffing_budget/?batch={batch.pk}')
        self.assertContains(page, '该批次已保存')
        self.assertEqual(len(page.context['upload_history']), 1)

    def test_invalid_budget_blocks_measurement_and_approval_too(self):
        batch = self.preview(invalid=True)
        self.assertTrue(batch.errors)
        self.assertTrue(any('人员预算' in error for error in batch.errors))
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(StaffingMeasurement.objects.exists())
        self.assertFalse(StaffingApproval.objects.filter(department=self.department).exists())

    def test_import_cannot_reduce_approved_headcount_and_rolls_back_other_sheets(self):
        approval = StaffingApproval.objects.create(department=self.department, period=self.period,
            headcount=8, basis='已生效核定')
        batch = self.preview()
        self.assertFalse(batch.errors)
        with self.assertRaisesMessage(ValidationError, '减编申请'):
            uploads.commit(self.user, batch.pk)
        approval.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(approval.headcount, 8)
        self.assertFalse(batch.committed)
        self.assertFalse(StaffingMeasurement.objects.exists())
        self.assertFalse(PersonnelBudgetVersion.objects.exists())
        self.assertEqual(ImportBatch.objects.count(), 1)

    def test_commit_failure_rolls_back_all_sheets_and_internal_batches(self):
        batch = self.preview()
        with patch('workforce.models.PersonnelBudgetVersion.objects.create', side_effect=ValidationError('写入失败')):
            with self.assertRaises(ValidationError):
                uploads.commit(self.user, batch.pk)
        self.assertFalse(StaffingMeasurement.objects.exists())
        self.assertFalse(StaffingApproval.objects.filter(department=self.department).exists())
        self.assertEqual(ImportBatch.objects.count(), 1)
        batch.refresh_from_db()
        self.assertFalse(batch.committed)

    def test_untouched_or_empty_sheets_can_be_skipped(self):
        batch = self.preview(only='staffing_approved')
        self.assertFalse(batch.errors)
        self.assertEqual(set(batch.metadata['parts']), {'staffing_approved'})
        uploads.commit(self.user, batch.pk)
        self.assertEqual(StaffingApproval.objects.get(department=self.department).headcount, 3)
        self.assertFalse(PersonnelBudgetVersion.objects.exists())
        self.assertFalse(StaffingMeasurement.objects.exists())

    def test_online_change_after_preview_rolls_back_other_sheet_updates(self):
        batch = self.preview()
        StaffingApproval.objects.create(department=self.department, period=self.period, headcount=8, basis='在线修改')
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(StaffingMeasurement.objects.exists())
        self.assertEqual(StaffingApproval.objects.get(department=self.department).headcount, 8)

    def test_old_template_entries_redirect_to_single_bundle_and_tabs_are_removed(self):
        for kind in SHEETS:
            response = self.client.get(f'/planning-upload/{kind}/?month=2026-11')
            self.assertRedirects(response, '/planning-upload/staffing_budget/?month=2026-11')
        for kind in ['staffing_budget', 'revenue_goals']:
            page = self.client.get(f'/planning-upload/{kind}/?month=2026-11')
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, 'class="upload-types"')
        headcount = self.client.get('/headcount/planning/?month=2026-11')
        self.assertContains(headcount, 'Excel导入编制与预算')
        self.assertNotContains(headcount, 'Excel导入核定编制')

    def test_http_preview_lists_all_sheets_and_confirm_saves_budget_chart(self):
        url = '/planning-upload/staffing_budget/?month=2026-11'
        response = self.client.post(url, {'version': 'V1', 'file': self.file()})
        self.assertEqual(response.status_code, 302)
        preview = self.client.get(response.url)
        for title in SHEETS.values():
            self.assertContains(preview, title)
        self.assertContains(preview, '确认保存')
        batch = ImportBatch.objects.get(kind='staffing_budget')
        response = self.client.post(response.url, {'action': 'commit', 'batch': batch.pk})
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get('/budgets/?month=2026-11'), '已保存预算')

    def test_bundle_keeps_origin_module_during_preview_and_save(self):
        for source, destination in [('headcount', '/headcount/planning/?month=2026-11'),
                                    ('budgets', '/budgets/?month=2026-11'),
                                    ('imports', None)]:
            with self.subTest(source=source):
                url = f'/planning-upload/staffing_budget/?month=2026-11&source={source}'
                part = 'personnel_budget' if source == 'budgets' else 'staffing_approved'
                response = self.client.post(url, {'version': 'V1', 'file': self.file(only=part)})
                self.assertEqual(response.status_code, 302)
                self.assertIn(f'source={source}', response.url)
                preview = self.client.get(response.url)
                self.assertEqual(preview.context['section'], source)
                batch = preview.context['upload_batch']
                saved = self.client.post(response.url, {'action': 'commit', 'batch': batch.pk})
                if destination:
                    self.assertRedirects(saved, destination)
                else:
                    self.assertRedirects(saved, response.url)
                    self.assertContains(self.client.get(saved.url), '该批次已保存')

    def test_budget_entry_plans_one_of_two_vacancies_and_preserves_staffing(self):
        from workforce.models import StaffingMember, StaffingRoster
        roster = StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=self.period.month, people_initialized=True)
        for i in range(5):
            StaffingMember.objects.create(name=f'成员{i}', position='设计师', business_level='L1', roster=roster)
        approval = StaffingApproval.objects.create(department=self.department, period=self.period, headcount=7)
        url = '/planning-upload/staffing_budget/?month=2026-11&source=budgets'
        def download():
            return load_workbook(io.BytesIO(self.client.get(url + '&download=1').content))
        def upload(book, version):
            output = io.BytesIO()
            book.save(output)
            return self.client.post(url, {'version': version, 'file': SimpleUploadedFile('人员预算.xlsx', output.getvalue())}, follow=True)
        book = download()
        self.assertEqual(book.sheetnames, ['人员预算', '年度预算汇总'])
        sheet = book.active
        self.assertEqual([c.value for c in sheet[1][:3]], ['手工填写 / 按需调整', '系统带出', '自动计算'])
        manual, system, calculated = [c.fill.fgColor.rgb for c in sheet[1][:3]]
        self.assertEqual(manual[-6:], 'C4DFFF')
        self.assertEqual(system[-6:], 'E4E7EC')
        self.assertEqual(calculated, system)
        columns = [c.value for c in sheet[2]]
        rows = [dict(zip(columns, r)) for r in list(sheet.rows)[2:] if r[2].value == self.department.name]
        roles, vacancy = rows
        self.assertEqual(roles['职级'].fill.fgColor.rgb, manual)
        self.assertEqual(roles['岗位名称'].fill.fgColor.rgb, system)
        self.assertEqual(vacancy['岗位名称'].fill.fgColor.rgb, manual)
        self.assertEqual(roles['年度合计'].fill.fgColor.rgb, calculated)
        self.assertEqual(roles['年度合计'].data_type, 'f')
        summary = book['年度预算汇总']
        group_summary = next(r for r in summary.rows if r[8].value == str(self.department.pk))
        self.assertEqual(group_summary[2].value, self.department.name)
        self.assertEqual(group_summary[7].data_type, 'f')
        self.assertEqual(group_summary[7].fill.fgColor.rgb, calculated)
        self.assertEqual([roles[k].value for k in ['小组核定', '小组在岗', '小组空缺', '现有在编', '计划招聘人数']], [7,5,2,5,0])
        self.assertIsNone(roles['职级'].value)
        self.assertContains(upload(book, 'V1'), '没有待保存')
        roles['职级'].value, roles['在编月实际薪酬合计'].value = 'P2', 40000
        vacancy['岗位名称'].value, vacancy['职级'].value = '运营', 'P1'
        vacancy['计划招聘人数'].value, vacancy['职级薪酬中位值'].value = 1, 6000
        roles['年度合计'].value = 1
        group_summary[7].value = 2
        batch = upload(book, 'V1').context['upload_batch']
        self.assertFalse(batch.errors)
        self.assertEqual(set(batch.metadata['parts']), {'personnel_budget'})
        uploads.commit(self.user, batch.pk)
        budget = PersonnelBudgetVersion.objects.get(department=self.department)
        self.assertEqual([r['新增编制'] for r in budget.rows], ['0','1'])
        self.assertEqual(sum(int(r['编制数']) for r in budget.rows), 6)
        self.assertEqual(sum(float(r['年度合计']) for r in budget.rows), 709320)
        approval.refresh_from_db()
        self.assertEqual(approval.headcount, 7)
        self.assertContains(upload(download(), 'V2'), '没有待保存')

    def test_budget_entry_ignores_other_sheets_in_legacy_workbook(self):
        response = self.client.post('/planning-upload/staffing_budget/?month=2026-11&source=budgets',
            {'version': 'V1', 'file': self.file()}, follow=True)
        batch = response.context['upload_batch']
        self.assertFalse(batch.errors)
        self.assertEqual(set(batch.metadata['parts']), {'personnel_budget'})

    def test_scope_revoked_and_closed_period_prevent_all_sheet_changes(self):
        editor = get_user_model().objects.create_user('bundle-editor')
        access = RevenueTeamAccess.objects.create(user=editor, team=self.team)
        batch = uploads.preview(editor, self.file(), 'staffing_budget', self.period, 'V1')
        access.delete()
        with self.assertRaises(ValidationError):
            uploads.commit(editor, batch.pk)
        batch = self.preview()
        self.period.closed = True
        self.period.save()
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(StaffingMeasurement.objects.exists())

    def test_downloaded_placeholder_rows_are_skipped_when_only_approval_is_filled(self):
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'staffing_budget', self.period)))
        sheet = book['核定编制']
        headers = [cell.value for cell in sheet[1]]
        line = next(line for line in range(2, sheet.max_row + 1)
                    if sheet.cell(line, headers.index('业务组编号') + 1).value == str(self.department.pk))
        sheet.cell(line, headers.index('核定编制数') + 1).value = 4
        sheet.cell(line, headers.index('依据') + 1).value = '本次核定'
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(self.user, SimpleUploadedFile('filled.xlsx', output.getvalue()),
                                'staffing_budget', self.period, 'V1')
        self.assertFalse(batch.errors)
        self.assertEqual(set(batch.metadata['parts']), {'staffing_approved'})
        uploads.commit(self.user, batch.pk)
        self.assertEqual(StaffingApproval.objects.get(department=self.department).headcount, 4)

    def test_empty_download_csv_and_missing_or_renamed_sheets_do_not_create_batches(self):
        content = uploads.workbook_bytes(self.user, 'staffing_budget', self.period)
        with self.assertRaises(ValidationError):
            uploads.preview(self.user, SimpleUploadedFile('empty.xlsx', content), 'staffing_budget', self.period, 'V1')
        with self.assertRaises(ValidationError):
            uploads.preview(self.user, SimpleUploadedFile('wrong.csv', b'a,b'), 'staffing_budget', self.period, 'V1')
        book = load_workbook(io.BytesIO(content))
        book['人员预算'].title = '改过名字的预算表'
        output = io.BytesIO()
        book.save(output)
        with self.assertRaisesMessage(ValidationError, '标准sheet'):
            uploads.preview(self.user, SimpleUploadedFile('renamed.xlsx', output.getvalue()),
                            'staffing_budget', self.period, 'V1')
        self.assertFalse(ImportBatch.objects.exists())

    def test_correct_group_id_with_wrong_team_is_blocked(self):
        book = load_workbook(io.BytesIO(self.file().read()))
        book['人员预算'].cell(2, 1).value = '其他团队'
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(self.user, SimpleUploadedFile('wrong-team.xlsx', output.getvalue()),
                                'staffing_budget', self.period, 'V1')
        self.assertTrue(any('团队' in error and '人员预算' in error for error in batch.errors))
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(StaffingMeasurement.objects.exists())

    def test_changed_partial_inputs_are_reported_instead_of_silently_skipped(self):
        for title, field, value in [('人员预算', '社保公积金费率', 28.5),
                                    ('人员预算', '编制数', 999),
                                    ('人员预算', '现有在编', 5),
                                    ('编制测算参数', '测算方法', '不存在的方法')]:
            with self.subTest(field=field):
                book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'staffing_budget', self.period)))
                for sheet_title, changes in [('核定编制', {'核定编制数': 4, '依据': '合法核定'}),
                                             (title, {field: value})]:
                    sheet = book[sheet_title]
                    headers = [cell.value for cell in sheet[1]]
                    line = next(line for line in range(2, sheet.max_row + 1)
                                if sheet.cell(line, headers.index('业务组编号') + 1).value == str(self.department.pk))
                    for key, changed in changes.items():
                        sheet.cell(line, headers.index(key) + 1).value = changed
                output = io.BytesIO()
                book.save(output)
                batch = uploads.preview(self.user, SimpleUploadedFile('partial.xlsx', output.getvalue()),
                                        'staffing_budget', self.period, 'V1')
                self.assertTrue(batch.errors)
                with self.assertRaises(ValidationError):
                    uploads.commit(self.user, batch.pk)
        self.assertFalse(StaffingApproval.objects.filter(department=self.department).exists())
