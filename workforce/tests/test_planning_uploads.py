import io
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from unittest import skipUnless
from threading import Event, Thread
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase
from openpyxl import Workbook, load_workbook

from workforce import planning_uploads as uploads
from workforce.company_scope import company_scope
from workforce.models import (Company, CostLine, ImportBatch, Period, RevenueGoal, RevenueRevision,
                              RevenueTeamAccess, RevenueUnit, StaffingApproval,
                              StaffingDepartment, StaffingMeasurement)
from workforce.workbook_styles import INPUT_FILL, REFERENCE_FILL


class PlanningUploadTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('upload-admin', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.team = RevenueUnit.objects.create(name='业务团队', is_team=True, department_targets_enabled=True)
        self.unit = RevenueUnit.objects.create(name='销售组', parent=self.team)
        self.department = StaffingDepartment.objects.create(name='包装组', group='视觉设计部', team=self.team)

    def file(self, kind, rows):
        book = Workbook()
        sheet = book.active
        sheet.append(uploads.HEADERS[kind])
        for row in rows:
            if kind == 'revenue_goals':
                is_team = str(row['目标单元编号']) == str(self.team.pk)
                row = {'团队': self.team.name, '部门/事业部': '—' if is_team else '未分类部门',
                       '填报层级': '团队总目标' if is_team else '部门/业务组目标',
                       '业务组/目标单元': row.get('名称'), **row}
            sheet.append([row.get(key, '') for key in uploads.HEADERS[kind]])
        output = io.BytesIO()
        book.save(output)
        return SimpleUploadedFile('planning.xlsx', output.getvalue())

    def budget_row(self, **changes):
        return dict({'业务组编号': str(self.department.pk), '组织名称': '包装组', '岗位名称': '设计师',
                     '职级': 'L2', '编制数': 3, '现有在编': 2, '在编月实际薪酬合计': 20000, '职级薪酬中位值': 10000,
                     '社保公积金费率': .285, '福利预算': 3000, '招聘预算': 2000}, **changes)

    def preview(self, kind, rows, **kwargs):
        return uploads.preview(self.user, self.file(kind, rows), kind, self.period, 'V1.0', **kwargs)

    def test_budget_preview_commit_refresh_and_idempotence(self):
        batch = self.preview('personnel_budget', [self.budget_row()])
        self.assertFalse(batch.errors)
        self.assertEqual(uploads.saved_budgets(self.user, 2026), [])
        uploads.commit(self.user, batch.pk)
        uploads.commit(self.user, batch.pk)
        response = self.client.get('/budgets/?month=2026-11')
        dashboard = response.context['budget_dashboard']
        self.assertEqual(dashboard['total'], 46760000)
        self.assertEqual(dashboard['people'], 3)
        self.assertEqual(dashboard['divisions'][0]['groups'][0]['people'], [])
        self.assertContains(response, '已保存预算')
        self.assertEqual(CostLine.objects.count(), 0)
        self.assertEqual(len(uploads.saved_budgets(self.user, 2026)), 1)

    def test_original_workbook_formulas_and_totals_are_supported(self):
        book = Workbook()
        sheet = book.active
        sheet.append(['人员预算测算表（年度 V1.0）'])
        sheet.append(['社保公积金综合企业费率', .285])
        headers = [key for key in uploads.HEADERS['personnel_budget'] if key != '业务组编号']
        sheet.append(headers)
        row = self.budget_row(**{'社保公积金费率': '=IF($B$2="","",$B$2)',
                                 '年度薪酬预算': '=ROUND(D4*F4*(1+$B$2)*12,2)',
                                 '年度合计': '=H4+I4+J4'})
        sheet.append([row.get(key, '') for key in headers])
        sheet.append(['合计'])
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(self.user, SimpleUploadedFile('original.xlsx', output.getvalue()),
                                'personnel_budget', self.period, 'V1.0')
        self.assertEqual(batch.errors, [])
        self.assertEqual(batch.metadata['total'], '467600.00')

    def test_invalid_budget_blocks_entire_batch(self):
        batch = self.preview('personnel_budget', [self.budget_row(), self.budget_row(**{'编制数': -1})])
        self.assertTrue(batch.errors)
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertEqual(uploads.saved_budgets(self.user, 2026), [])

    def test_new_version_retains_old_budget_and_conflicting_preview_is_rejected(self):
        first = self.preview('personnel_budget', [self.budget_row()])
        stale = self.preview('personnel_budget', [self.budget_row()])
        uploads.commit(self.user, first.pk)
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, stale.pk)
        duplicate = self.preview('personnel_budget', [self.budget_row()])
        self.assertTrue(duplicate.errors)
        next_batch = uploads.preview(self.user, self.file('personnel_budget', [self.budget_row(**{'职级薪酬中位值': 9000})]),
                                     'personnel_budget', self.period, 'V2')
        uploads.commit(self.user, next_batch.pk)
        self.assertEqual(uploads.saved_budgets(self.user, 2026)[0].version, 'V2')
        self.assertEqual(uploads.saved_budgets(self.user, 2026, 'V1.0')[0].version, 'V1.0')

    def test_goal_upload_reuses_revisions_and_dates(self):
        rows = [{'目标单元编号': self.team.pk, '名称': self.team.name, '营收目标': 1000000,
                 '开始日期': '2026-11-01', '结束日期': '2026-11-30'},
                {'目标单元编号': self.unit.pk, '名称': self.unit.name, '营收目标': 500000,
                 '人均营收目标': 100000, '开始日期': '2026-11-01', '结束日期': '2026-11-30'}]
        batch = self.preview('revenue_goals', rows)
        self.assertEqual(batch.errors, [])
        uploads.commit(self.user, batch.pk)
        self.assertEqual(RevenueGoal.objects.get(unit=self.unit).per_capita_value, 100000)
        self.assertTrue(RevenueRevision.objects.filter(team=self.team).exists())

    def test_measurement_does_not_approve_and_approval_is_explicit(self):
        row = {'业务组编号': self.department.pk, '组织名称': self.department.name, '测算方法': '比例法',
               '业务人数': 20, '支撑比例（%）': 10, '依据': '工作量测算'}
        batch = self.preview('staffing_inputs', [row])
        self.assertEqual(batch.errors, [])
        uploads.commit(self.user, batch.pk)
        self.assertEqual(StaffingMeasurement.objects.count(), 1)
        self.assertEqual(StaffingApproval.objects.count(), 0)
        row = {'业务组编号': self.department.pk, '组织名称': self.department.name,
               '核定编制数': 3, '依据': '已核定'}
        batch = self.preview('staffing_approved', [row])
        uploads.commit(self.user, batch.pk)
        self.assertEqual(StaffingApproval.objects.get().headcount, 3)

    def test_scope_revoked_closed_period_and_owner_rechecked(self):
        other = get_user_model().objects.create_user('upload-editor')
        access = RevenueTeamAccess.objects.create(user=other, team=self.team)
        batch = uploads.preview(other, self.file('personnel_budget', [self.budget_row()]),
                                'personnel_budget', self.period, 'V1.0')
        access.delete()
        with self.assertRaises(ValidationError):
            uploads.commit(other, batch.pk)
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.period.closed = True
        self.period.save()
        with self.assertRaises(ValidationError):
            self.preview('personnel_budget', [self.budget_row()])

    def test_http_upload_preview_confirm_and_download(self):
        url = '/planning-upload/personnel_budget/?month=2026-11'
        response = self.client.get(url + '&download=1')
        self.assertRedirects(response, '/planning-upload/staffing_budget/?month=2026-11&download=1')
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'personnel_budget', self.period)))
        self.assertIn('业务组编号', [cell.value for cell in book['数据'][1]])
        response = self.client.post(url, {'version': 'V1.0', 'file': self.file('personnel_budget', [self.budget_row()])})
        self.assertEqual(response.status_code, 302)
        preview_url = response.url
        response = self.client.get(preview_url)
        self.assertContains(response, '确认保存')
        batch = ImportBatch.objects.get(kind='personnel_budget')
        response = self.client.post(preview_url, {'action': 'commit', 'batch': batch.pk})
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get('/budgets/?month=2026-11'), '已保存预算')

    def test_saved_year_never_mixes_missing_groups_with_simulated_budget(self):
        batch = self.preview('personnel_budget', [self.budget_row()])
        uploads.commit(self.user, batch.pk)
        m = StaffingDepartment.objects.create(name='拍摄组', group='视频部', team=self.team)
        response = self.client.get('/budgets/', {'month': '2026-11', 'division': m.group})
        self.assertFalse(response.context['budget_rows'])
        self.assertEqual(response.context['budget_dashboard']['groups'], 0)
        self.assertNotContains(response, '模拟预算</span>')

    def test_monthly_roster_management_group_budget_remains_visible(self):
        from workforce.models import StaffingRoster
        self.department.group = '事业部管理'
        self.department.save()
        StaffingRoster.objects.create(department=self.department, period=self.period,
            as_of=date(2026, 11, 16), source='目录验证', first_organization='业务客户事业部')
        batch = self.preview('personnel_budget', [self.budget_row()])
        uploads.commit(self.user, batch.pk)
        response = self.client.get('/budgets/?month=2026-11')
        self.assertTrue(response.context['budget_rows'])
        self.assertEqual(response.context['budget_dashboard']['total'], 46760000)
        self.assertEqual(response.context['budget_dashboard']['divisions'][0]['name'], '业务客户事业部')
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'personnel_budget', self.period)))
        headers = [cell.value for cell in book['数据'][1]]
        row = next(row for row in book['数据'].iter_rows(min_row=2, values_only=True)
                   if row[0] == str(self.department.pk))
        self.assertEqual(Decimal(row[headers.index('职级薪酬中位值')]), Decimal('10000'))

    def test_closed_after_preview_and_online_edits_block_commit(self):
        row = {'业务组编号': self.department.pk, '组织名称': self.department.name,
               '核定编制数': 3, '依据': '已核定'}
        batch = self.preview('staffing_approved', [row])
        StaffingApproval.objects.create(department=self.department, period=self.period, headcount=5, basis='在线调整')
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertEqual(StaffingApproval.objects.get().headcount, 5)
        self.period.closed = True
        self.period.save()
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)

    def test_goal_excel_dates_and_parent_mismatch(self):
        row = {'目标单元编号': self.unit.pk, '名称': self.unit.name, '营收目标': 500000,
               '开始日期': date(2026, 11, 1), '结束日期': date(2026, 11, 30)}
        batch = self.preview('revenue_goals', [row])
        self.assertEqual(batch.errors, [])
        bad = dict(row, 结束日期='2026-12-31')
        batch = self.preview('revenue_goals', [bad])
        self.assertTrue(batch.errors)
        self.assertEqual(RevenueGoal.objects.count(), 0)

    def test_invalid_inputs_and_unknown_formula_are_rejected(self):
        for updates in [{'社保公积金费率': '=SUM(A1:A3)'}, {'职级薪酬中位值': 'NaN'},
                        {'职级薪酬中位值': '=1+2'}, {'编制数': '1.5'}, {'社保公积金费率': '28.5'}]:
            with self.subTest(updates=updates):
                batch = self.preview('personnel_budget', [self.budget_row(**updates)])
                self.assertTrue(batch.errors)

    def test_budget_scope_and_history_are_preserved(self):
        batch = self.preview('personnel_budget', [self.budget_row()])
        uploads.commit(self.user, batch.pk)
        record = uploads.saved_budgets(self.user, 2026)[0]
        with self.assertRaises(ValidationError):
            record.save()
        with self.assertRaises(ValidationError):
            record.delete()
        viewer = get_user_model().objects.create_user('no-budget-access')
        self.assertEqual(uploads.saved_budgets(viewer, 2026), [])
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(f'/planning-upload/personnel_budget/?batch={batch.pk}').status_code, 404)

    def test_template_and_online_pages_have_upload_entry_points(self):
        self.assertContains(self.client.get('/targets/?month=2026-11'), 'Excel导入经营目标')
        self.assertContains(self.client.get('/headcount/planning/?month=2026-11'), 'Excel导入编制与预算')
        for kind in uploads.HEADERS:
            book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, kind, self.period)))
            data_sheet = next(sheet for sheet in book if '营收目标' in [cell.value for cell in sheet[1]]) if kind == 'revenue_goals' else book['数据']
            self.assertEqual([cell.value for cell in data_sheet[1]], uploads.HEADERS[kind])

    def test_goal_template_separates_teams_and_prefills_department_paths(self):
        other_team = RevenueUnit.objects.create(name='另一个销售团队', is_team=True)
        other_unit = RevenueUnit.objects.create(name=self.unit.name, parent=other_team)
        StaffingDepartment.objects.create(name=self.unit.name, group='客户事业部',
            team=self.team, revenue_unit=self.unit)
        StaffingDepartment.objects.create(name=other_unit.name, group='渠道事业部',
            team=other_team, revenue_unit=other_unit)
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'revenue_goals', self.period)))
        found = {}
        for sheet in book:
            headers = [cell.value for cell in sheet[1]]
            if '营收目标' not in headers:
                continue
            self.assertTrue({'团队', '部门/事业部', '业务组/目标单元', '填报层级'}.issubset(headers))
            teams = set()
            for values in sheet.iter_rows(min_row=2, values_only=True):
                row = dict(zip(headers, values))
                found[str(row['目标单元编号'])] = (sheet.title, row)
                teams.add(row['团队'])
            self.assertEqual(len(teams), 1)
        own_sheet, own = found[str(self.unit.pk)]
        other_sheet, other = found[str(other_unit.pk)]
        self.assertNotEqual(own_sheet, other_sheet)
        self.assertEqual((own['团队'], own['部门/事业部'], own['业务组/目标单元']),
                         (self.team.name, '客户事业部', self.unit.name))
        self.assertEqual(other['团队'], other_team.name)
        self.assertEqual(found[str(self.team.pk)][1]['填报层级'], '团队总目标')

    def test_goal_upload_rejects_wrong_team_and_department_even_with_valid_id(self):
        raw = {'目标单元编号': str(self.unit.pk), '名称': self.unit.name,
               '团队': '杭州', '部门/事业部': '错误部门', '填报层级': '部门/业务组目标',
               '开始日期': '2026-11-01', '结束日期': '2026-11-30', '营收目标': '1000', '_row': 2}
        _, errors = uploads.validate(self.user, [raw], 'revenue_goals', self.period, 'V1')
        self.assertTrue(errors)

    def test_goal_import_reads_all_team_sheets_and_reports_sheet_of_errors(self):
        book = Workbook()
        headers = ['目标单元编号', '名称', '开始日期', '结束日期', '营收目标', '人均营收目标']
        for sheet, unit in [(book.active, self.team), (book.create_sheet('第二团队'), self.unit)]:
            sheet.append(headers)
            sheet.append([str(unit.pk), unit.name, '2026-11-01', '2026-11-30', 1000, None])
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(self.user, SimpleUploadedFile('teams.xlsx', output.getvalue()),
                                'revenue_goals', self.period, 'V1')
        self.assertFalse(batch.errors)
        self.assertEqual(len(batch.rows), 2)
        uploads.commit(self.user, batch.pk)
        self.assertTrue(RevenueGoal.objects.filter(unit=self.unit, period=self.period).exists())
        book['第二团队'].cell(2, 5).value = -1
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(self.user, SimpleUploadedFile('bad-teams.xlsx', output.getvalue()),
                                'revenue_goals', self.period, 'V2')
        self.assertTrue(any('第二团队' in error for error in batch.errors))

    def test_goal_download_roundtrip_uses_unit_ids_for_same_named_groups(self):
        other_team = RevenueUnit.objects.create(name='第二业务团队', is_team=True)
        other_unit = RevenueUnit.objects.create(name=self.unit.name, parent=other_team)
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'revenue_goals', self.period)))
        targets = {self.unit.pk: 12345, other_unit.pk: 67890}
        for sheet in list(book):
            headers = [cell.value for cell in sheet[1]]
            if '营收目标' not in headers:
                continue
            for line in range(sheet.max_row, 1, -1):
                key = int(sheet.cell(line, headers.index('目标单元编号') + 1).value)
                if key not in targets:
                    sheet.delete_rows(line)
                else:
                    sheet.cell(line, headers.index('营收目标') + 1).value = targets[key]
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(self.user, SimpleUploadedFile('filled-teams.xlsx', output.getvalue()),
                                'revenue_goals', self.period, 'V1')
        self.assertFalse(batch.errors)
        uploads.commit(self.user, batch.pk)
        for key, value in targets.items():
            self.assertEqual(RevenueGoal.objects.get(unit_id=key, period=self.period).value, value)

    def test_goal_template_contains_only_authorized_teams(self):
        editor = get_user_model().objects.create_user('single-team-editor')
        RevenueTeamAccess.objects.create(user=editor, team=self.team)
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(editor, 'revenue_goals', self.period)))
        headers = [cell.value for cell in book['目录'][2]]
        rows = [dict(zip(headers, values)) for values in book['目录'].iter_rows(min_row=3, values_only=True)]
        self.assertEqual({row['团队'] for row in rows}, {self.team.name})
        self.assertEqual({row['目标单元编号'] for row in rows}, {str(self.team.pk), str(self.unit.pk)})

    def test_department_reclassification_after_goal_preview_blocks_commit(self):
        row = {'目标单元编号': self.unit.pk, '名称': self.unit.name, '营收目标': 500000,
               '开始日期': '2026-11-01', '结束日期': '2026-11-30'}
        batch = self.preview('revenue_goals', [row])
        self.assertFalse(batch.errors)
        StaffingDepartment.objects.create(name=self.unit.name, group='新的事业部',
            team=self.team, revenue_unit=self.unit)
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(RevenueGoal.objects.filter(unit=self.unit, period=self.period).exists())

    def test_incomplete_team_sheet_blocks_whole_workbook(self):
        book = Workbook()
        headers = ['目标单元编号', '名称', '开始日期', '结束日期', '营收目标', '人均营收目标']
        book.active.append(headers)
        book.active.append([str(self.team.pk), self.team.name, '2026-11-01', '2026-11-30', 1000, None])
        broken = book.create_sheet('杭州目标表')
        broken.append([value if value != '营收目标' else '营业收入目标' for value in headers])
        broken.append([str(self.unit.pk), self.unit.name, '2026-11-01', '2026-11-30', 2000, None])
        output = io.BytesIO()
        book.save(output)
        with self.assertRaisesMessage(ValidationError, '杭州目标表'):
            uploads.preview(self.user, SimpleUploadedFile('incomplete.xlsx', output.getvalue()),
                            'revenue_goals', self.period, 'V1')
        self.assertFalse(ImportBatch.objects.filter(kind='revenue_goals').exists())

    def test_first_goal_template_has_fillable_sheet_and_skips_example(self):
        company = Company.objects.create(name='首次目标验收')
        with company_scope(company.pk):
            period = Period.objects.create(month=self.period.month)
            content = uploads.workbook_bytes(self.user, 'revenue_goals', period)
            book = load_workbook(io.BytesIO(content))
            self.assertIn('目标填报', book.sheetnames)
            self.assertIn('填写示例', book.sheetnames)
            self.assertEqual(book.active.title, '目标填报')
            sheet = book['目标填报']
            self.assertEqual([cell.value for cell in sheet[1]], uploads.HEADERS['revenue_goals'])
            self.assertEqual((sheet['A2'].fill.fgColor, sheet['I2'].fill.fgColor),
                             (INPUT_FILL.fgColor, REFERENCE_FILL.fgColor))
            dropdown, = sheet.data_validations.dataValidation
            self.assertIn('D2', dropdown)
            self.assertIn('D5001', dropdown)
            self.assertFalse(dropdown.showDropDown)
            self.assertEqual(dropdown.formula1, '"团队总目标,部门/业务组目标"')
            first, second = list(book['填写示例'].values)[2:]
            self.assertEqual((first[3], second[3]), ('团队总目标', '部门/业务组目标'))
            self.assertEqual(first[0], second[0])
            self.assertIsNone(first[7])
            with self.assertRaisesMessage(ValidationError, '没有可导入的明细'):
                uploads.preview(self.user, SimpleUploadedFile('blank.xlsx', content),
                                'revenue_goals', period, 'V1')

            team = RevenueUnit.objects.create(name='首次目标团队', is_team=True)
            row = self.new_goal_row(**{'团队': team.name})
            for column, field in enumerate(uploads.HEADERS['revenue_goals'], 1):
                sheet.cell(2, column, row.get(field))
            output = io.BytesIO()
            book.save(output)
            batch = uploads.preview(self.user, SimpleUploadedFile('goal.xlsx', output.getvalue()),
                                    'revenue_goals', period, 'V1')
            self.assertEqual(batch.errors, [])
            self.assertEqual(len(batch.metadata['preview_rows']), 1)
            self.assertFalse(RevenueGoal.objects.exists())
            uploads.commit(self.user, batch.pk)
            self.assertEqual(RevenueGoal.objects.get().value, 120000)

    def new_goal_row(self, **changes):
        return {'目标单元编号': '', '团队': self.team.name, '部门/事业部': '新渠道事业部',
                '业务组/目标单元': '新渠道组', '填报层级': '部门/业务组目标',
                '开始日期': '2026-11-01', '结束日期': '2026-11-30',
                '营收目标': '120000', '人均营收目标': '30000', **changes}

    def test_existing_team_template_offers_dropdown_only_for_new_rows(self):
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'revenue_goals', self.period)))
        sheet = next(sheet for sheet in book if sheet['D1'].value == '填报层级' and sheet['G1'].value == '营收目标')
        dropdown, = sheet.data_validations.dataValidation
        self.assertNotIn('D2', dropdown)
        self.assertIn(f'D{sheet.max_row + 1}', dropdown)
        self.assertEqual(sheet['D2'].fill.fgColor, REFERENCE_FILL.fgColor)
        self.assertEqual(sheet.column_dimensions['D'].fill.fgColor, INPUT_FILL.fgColor)

    def test_blank_id_creates_group_only_after_confirmation_and_assigns_id(self):
        before = (RevenueUnit.objects.count(), StaffingDepartment.objects.count())
        batch = self.preview('revenue_goals', [self.new_goal_row()])
        self.assertFalse(batch.errors)
        self.assertEqual((RevenueUnit.objects.count(), StaffingDepartment.objects.count()), before)
        self.assertIn('新增', batch.metadata['preview_rows'][0]['_decision'])
        uploads.commit(self.user, batch.pk)
        unit = RevenueUnit.objects.get(parent=self.team, name='新渠道组')
        department = StaffingDepartment.objects.get(revenue_unit=unit)
        self.assertEqual((department.group, department.team_id, department.method),
                         ('新渠道事业部', self.team.pk, 'revenue'))
        self.assertEqual(RevenueGoal.objects.get(unit=unit).value, 120000)
        batch.refresh_from_db()
        self.assertEqual(batch.metadata['preview_rows'][0]['目标单元编号'], str(unit.pk))
        uploads.commit(self.user, batch.pk)
        self.assertEqual(RevenueUnit.objects.filter(parent=self.team, name='新渠道组').count(), 1)
        book = load_workbook(io.BytesIO(uploads.workbook_bytes(self.user, 'revenue_goals', self.period)))
        self.assertEqual(uploads.HEADERS['revenue_goals'][-1], '目标单元编号')
        row = next(dict(zip([cell.value for cell in sheet[1]], values))
                   for sheet in book if '营收目标' in [cell.value for cell in sheet[1]]
                   for values in sheet.iter_rows(min_row=2, values_only=True)
                   if str(values[-1]) == str(unit.pk))
        self.assertEqual(row['业务组/目标单元'], '新渠道组')

    def test_blank_id_existing_full_path_updates_instead_of_creating_duplicate(self):
        StaffingDepartment.objects.create(name=self.unit.name, team=self.team,
            group='销售事业部', revenue_unit=self.unit, method='revenue')
        batch = self.preview('revenue_goals', [self.new_goal_row(**{
            '部门/事业部': '销售事业部', '业务组/目标单元': self.unit.name})])
        self.assertFalse(batch.errors)
        self.assertEqual(batch.metadata['preview_rows'][0]['_decision'], '更新目标')
        uploads.commit(self.user, batch.pk)
        self.assertEqual(RevenueGoal.objects.get(unit=self.unit).value, 120000)
        self.assertEqual(RevenueUnit.objects.filter(parent=self.team, name=self.unit.name).count(), 1)

    def test_new_goal_scope_conflicting_names_and_invalid_rows_are_blocked(self):
        editor = get_user_model().objects.create_user('new-group-editor')
        RevenueTeamAccess.objects.create(user=editor, team=self.team)
        other = RevenueUnit.objects.create(name='无权团队', is_team=True)
        for changes in [{'团队': other.name}, {'团队': '凭空新增团队'},
                        {'部门/事业部': ''}, {'业务组/目标单元': ''},
                        {'业务组/目标单元': self.unit.name, '部门/事业部': '错归属'},
                        {'营收目标': '-1'}]:
            with self.subTest(changes=changes):
                batch = uploads.preview(editor, self.file('revenue_goals', [self.new_goal_row(**changes)]),
                                        'revenue_goals', self.period, 'V1')
                self.assertTrue(batch.errors)
                with self.assertRaises(ValidationError):
                    uploads.commit(editor, batch.pk)
        self.assertFalse(RevenueUnit.objects.filter(name='新渠道组').exists())

    def test_new_group_preview_detects_a_concurrent_creation(self):
        batch = self.preview('revenue_goals', [self.new_goal_row()])
        self.assertFalse(batch.errors)
        unit = RevenueUnit.objects.create(parent=self.team, name='新渠道组')
        StaffingDepartment.objects.create(name=unit.name, team=self.team,
            group='新渠道事业部', revenue_unit=unit, method='revenue')
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(RevenueGoal.objects.filter(unit=unit).exists())

    def test_new_group_closed_month_and_revoked_access_do_not_create_organizations(self):
        editor = get_user_model().objects.create_user('revoked-group-editor')
        access = RevenueTeamAccess.objects.create(user=editor, team=self.team)
        batch = uploads.preview(editor, self.file('revenue_goals', [self.new_goal_row()]),
                                'revenue_goals', self.period, 'V1')
        self.assertFalse(batch.errors)
        access.delete()
        with self.assertRaises(ValidationError):
            uploads.commit(editor, batch.pk)
        batch = self.preview('revenue_goals', [self.new_goal_row()])
        self.period.closed = True
        self.period.save()
        with self.assertRaises(ValidationError):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(RevenueUnit.objects.filter(name='新渠道组').exists())

    def test_new_groups_with_same_name_in_different_teams_are_distinct(self):
        other = RevenueUnit.objects.create(name='另一个新组团队', is_team=True)
        batch = self.preview('revenue_goals', [self.new_goal_row(), self.new_goal_row(**{'团队': other.name})])
        self.assertFalse(batch.errors)
        uploads.commit(self.user, batch.pk)
        self.assertEqual(RevenueUnit.objects.filter(name='新渠道组').count(), 2)

    def test_admin_import_creates_teams_and_goals_in_one_confirmation(self):
        first, second = '新增测试团队甲', '新增测试团队乙'
        team_goal = self.new_goal_row(**{'团队': first, '部门/事业部': '', '业务组/目标单元': '',
            '填报层级': '团队总目标', '营收目标': '450000', '人均营收目标': '', '结束日期': '2026-11-25'})
        first_child = self.new_goal_row(**{'团队': first, '结束日期': '2026-11-25'})
        unknown = self.new_goal_row(**{'团队': second, '业务组/目标单元': '另一个测试目标'})
        batch = self.preview('revenue_goals', [first_child, team_goal, unknown, self.new_goal_row()])
        self.assertEqual(batch.errors, [])
        self.assertFalse(RevenueUnit.objects.filter(name__in=[first, second]).exists())
        self.assertContains(self.client.get(f'/planning-upload/revenue_goals/?batch={batch.pk}'), '新增团队')
        uploads.commit(self.user, batch.pk)
        uploads.commit(self.user, batch.pk)
        self.assertEqual(RevenueUnit.objects.filter(is_team=True, name__in=[first, second]).count(), 2)
        self.assertEqual(RevenueGoal.objects.get(unit__name=first, unit__is_team=True).value, 450000)
        goal = RevenueGoal.objects.get(unit__parent__name=first, unit__name='新渠道组')
        self.assertEqual((goal.value, goal.end_date), (120000, date(2026, 11, 25)))
        self.assertTrue(RevenueGoal.objects.filter(unit__parent__name=second, unit__name='另一个测试目标').exists())
        self.assertTrue(RevenueGoal.objects.filter(unit__parent=self.team, unit__name='新渠道组').exists())

    def test_import_of_missing_team_detects_creation_since_preview(self):
        row = self.new_goal_row(**{'团队': '并发登记团队'})
        batch = self.preview('revenue_goals', [row])
        self.assertEqual(batch.errors, [])
        team = RevenueUnit.objects.create(name=row['团队'], is_team=True)
        with self.assertRaisesMessage(ValidationError, '识别结果已变化'):
            uploads.commit(self.user, batch.pk)
        self.assertFalse(RevenueGoal.objects.filter(unit__parent=team).exists())

    def test_existing_staffing_group_is_not_silently_converted_to_revenue_method(self):
        batch = self.preview('revenue_goals', [self.new_goal_row(**{
            '部门/事业部': self.department.group, '业务组/目标单元': self.department.name})])
        self.assertTrue(batch.errors)
        self.department.refresh_from_db()
        self.assertIsNone(self.department.revenue_unit_id)

    def test_new_goal_preview_labels_creation_and_saved_batch_remains_viewable(self):
        url = '/planning-upload/revenue_goals/?month=2026-11'
        response = self.client.post(url, {'version': 'V1', 'file': self.file('revenue_goals', [self.new_goal_row()])})
        self.assertEqual(response.status_code, 302)
        preview_url = response.url
        self.assertContains(self.client.get(preview_url), '新增部门及目标单元')
        batch = ImportBatch.objects.filter(kind='revenue_goals').latest('pk')
        self.assertEqual(self.client.post(preview_url, {'action': 'commit', 'batch': batch.pk}).status_code, 302)
        self.assertContains(self.client.get(preview_url), '该批次已保存')

    def test_new_group_failure_rolls_back_organization_and_revision_creation(self):
        batch = self.preview('revenue_goals', [self.new_goal_row()])
        before = (RevenueUnit.objects.count(), StaffingDepartment.objects.count(), RevenueRevision.objects.count())
        with patch('workforce.planning_uploads.save_values', side_effect=ValidationError('保存目标失败')):
            with self.assertRaises(ValidationError):
                uploads.commit(self.user, batch.pk)
        self.assertEqual((RevenueUnit.objects.count(), StaffingDepartment.objects.count(), RevenueRevision.objects.count()), before)
        batch.refresh_from_db()
        self.assertFalse(batch.committed)

    def test_new_group_enables_team_targets_and_committed_batch_can_be_reopened(self):
        self.team.department_targets_enabled = False
        self.team.save()
        batch = self.preview('revenue_goals', [self.new_goal_row()])
        uploads.commit(self.user, batch.pk)
        self.team.refresh_from_db()
        self.assertTrue(self.team.department_targets_enabled)
        uploads.commit(self.user, batch.pk)
        self.assertContains(self.client.get(f'/planning-upload/revenue_goals/?batch={batch.pk}'), '该批次已保存')

    def test_new_row_in_same_department_is_labeled_without_creating_another_department(self):
        batch = self.preview('revenue_goals', [self.new_goal_row(**{'部门/事业部': self.department.group})])
        self.assertFalse(batch.errors)
        self.assertEqual(batch.metadata['preview_rows'][0]['_decision'], '新增目标单元')

    def test_repeat_blank_id_upload_after_creation_updates_existing_target(self):
        first = self.preview('revenue_goals', [self.new_goal_row()])
        uploads.commit(self.user, first.pk)
        second = self.preview('revenue_goals', [self.new_goal_row(**{'营收目标': '240000'})])
        self.assertFalse(second.errors)
        self.assertEqual(second.metadata['preview_rows'][0]['_decision'], '更新目标')
        uploads.commit(self.user, second.pk)
        unit = RevenueUnit.objects.get(parent=self.team, name='新渠道组')
        self.assertEqual(RevenueGoal.objects.get(unit=unit).value, 240000)


@skipUnless(connection.vendor == 'postgresql', '需要PostgreSQL并发及外键锁')
class GoalOrganizationConcurrencyTests(TransactionTestCase):
    def test_online_and_excel_creation_in_different_months_serialize_without_deadlock(self):
        from workforce.models import Organization
        from workforce.revenue import change_revenue
        user = get_user_model().objects.create_superuser('concurrent-group-admin', password=None)
        team = RevenueUnit.objects.create(name='并发目标团队', is_team=True)
        first = Period.objects.create(month=date(2027, 1, 1))
        second = Period.objects.create(month=date(2027, 2, 1))
        row = {'目标单元编号': '', '团队': team.name, '部门/事业部': '并发事业部',
               '业务组/目标单元': '并发新增组', '填报层级': '',
               '开始日期': '2027-01-01', '结束日期': '2027-01-31', '营收目标': '1000'}
        book = Workbook()
        book.active.append(uploads.HEADERS['revenue_goals'])
        book.active.append([row.get(key, '') for key in uploads.HEADERS['revenue_goals']])
        output = io.BytesIO()
        book.save(output)
        batch = uploads.preview(user, SimpleUploadedFile('race.xlsx', output.getvalue()),
                                'revenue_goals', first, 'V1')
        self.assertFalse(batch.errors)
        locked, online_started, online_inserted = Event(), Event(), Event()
        excel_errors, online_errors = [], []
        validate = uploads.validate
        save_unit = RevenueUnit.save

        def pause_after_lock(*args):
            result = validate(*args)
            locked.set()
            if not online_started.wait(5):
                raise RuntimeError('在线新增未启动')
            return result

        def observe_unit_save(unit, *args, **kwargs):
            from threading import current_thread
            if not unit.pk and not unit.is_team and current_thread().name == 'excel-writer':
                online_inserted.wait(.5)
            result = save_unit(unit, *args, **kwargs)
            if not unit.is_team and current_thread().name == 'online-writer':
                online_inserted.set()
            return result

        def excel_writer():
            close_old_connections()
            try:
                uploads.commit(user, batch.pk)
            except Exception as exc:
                excel_errors.append(exc)
            finally:
                close_old_connections()

        def online_writer():
            close_old_connections()
            try:
                if not locked.wait(5):
                    raise RuntimeError('Excel未取得团队锁')
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '2s'")
                with transaction.atomic():
                    Period.objects.select_for_update().get(pk=second.pk)
                    online_started.set()
                    change_revenue(SimpleNamespace(user=user, POST={
                        'action': 'add_revenue_department', 'team': str(team.pk), 'name': '并发新增组'}),
                        {'orgs': Organization.objects.none(), 'period': second, 'selected_org': ''})
            except Exception as exc:
                online_errors.append(exc)
            finally:
                close_old_connections()

        with patch('workforce.planning_uploads.validate', side_effect=pause_after_lock), \
                patch.object(RevenueUnit, 'save', observe_unit_save):
            threads = [Thread(target=excel_writer, name='excel-writer'), Thread(target=online_writer, name='online-writer')]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertTrue(all(isinstance(exc, ValidationError) for exc in online_errors), online_errors)
        self.assertTrue(all(isinstance(exc, ValidationError) for exc in excel_errors), excel_errors)
        self.assertEqual(RevenueUnit.objects.filter(parent=team, name='并发新增组').count(), 1)
