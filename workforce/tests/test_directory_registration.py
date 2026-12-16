import io
from datetime import date

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import load_workbook

from workforce import models as m
from workforce.staffing_dashboard import division_catalogue


class DirectoryRegistrationTests(TestCase):
    url = '/headcount/directory-import/'

    def setUp(self):
        self.user = get_user_model().objects.create_user('directory-owner')
        self.team = m.RevenueUnit.objects.create(name='登记测试团队', is_team=True)
        self.access = m.RevenueTeamAccess.objects.create(user=self.user, team=self.team)
        self.client.force_login(self.user)

    def upload(self, rows, percent_cell=None, *, legacy_basis=False):
        response = self.client.get(self.url + '?download=1')
        self.assertEqual(response.status_code, 200)
        book = load_workbook(io.BytesIO(response.content))
        sheet = book['登记名单']
        self.assertEqual([c.value for c in sheet[1]][:5], ['团队', '部门/事业部', '业务组', '测算月份', '测算方法'])
        sheet.delete_rows(2, sheet.max_row)
        if legacy_basis:
            sheet.insert_cols(11)
            sheet.cell(1, 11, '依据')
            sheet.insert_cols(14)
            sheet.cell(1, 14, '核定依据')
        if any(len(row) == 4 for row in rows):
            sheet.delete_cols(4, sheet.max_column)
            sheet.cell(1, 4, '业务组编号')
        for row in rows:
            sheet.append(row)
        if percent_cell:
            sheet[percent_cell].number_format = '0%'
        return self.upload_book(book)

    def upload_book(self, book):
        out = io.BytesIO()
        book.save(out)
        response = self.client.post(self.url, {'file': SimpleUploadedFile('名单.xlsx', out.getvalue())}, follow=True)
        self.assertEqual(response.status_code, 200)
        return response.context['batch']

    def confirm(self, batch):
        return self.client.post(self.url, {'batch': batch.pk}, follow=True)

    def test_one_sheet_fill_missing_group_and_leave_existing_estimate_untouched(self):
        period = m.Period.objects.create(month=date(2026, 12, 1))
        self.confirm(self.upload([[self.team.name, '支持部门', '比例组', '2026-12', '比例法', 80, 10, '', '', '', '原依据'],
                                 [self.team.name, '支持部门', '待补组']], legacy_basis=True))
        book = load_workbook(io.BytesIO(self.client.get(self.url, {'download': 1, 'month': str(period)}).content))
        self.assertEqual(book.sheetnames, ['登记名单'])
        sheet = book.active
        rows = {r[2].value: r for r in list(sheet.rows)[1:]}
        self.assertEqual(rows['比例组'][4].value, '比例法')
        self.assertEqual([c.value for c in sheet[1]][10:], ['测算编制（人）', '核定编制（人）', '业务组编号', '下载时记录'])
        self.assertEqual(rows['比例组'][10].data_type, 'f')
        self.assertEqual(m.StaffingMeasurement.objects.get().basis, '原依据')
        self.assertIsNone(rows['待补组'][4].value)
        self.assertFalse(self.upload_book(book).metadata['preview'])
        original = m.StaffingMeasurement.objects.get()
        original.basis = '下载后另行更新'
        original.save()
        empty = rows['待补组']
        for i, value in {4: '工时法', 7: 320, 8: 160, 9: 100}.items():
            empty[i].value = value
        batch = self.upload_book(book)
        self.assertFalse(batch.errors)
        self.assertEqual([r['name'] for r in batch.metadata['preview']], ['待补组'])
        self.assertContains(self.confirm(batch), '已保存')
        original.refresh_from_db()
        self.assertEqual(original.basis, '下载后另行更新')
        self.assertEqual(m.StaffingMeasurement.objects.get(department__name='待补组').inputs['work_hours'], '320')
        rows['比例组'][5].value = 90
        self.assertTrue(self.upload_book(book).errors)

    def test_measurement_and_optional_approval_share_one_new_group_row(self):
        period = m.Period.objects.create(month=date(2026, 12, 1))
        batch = self.upload([[self.team.name, '支持部', '运营组', str(period), '比例法',
            80, 10, '', '', '', '业务支持比例', 999, 6, '十二月审批单']], legacy_basis=True)
        self.assertEqual(batch.errors, [])
        row = batch.metadata['preview'][0]
        self.assertEqual((row['measurement']['suggested'], row['approval']['headcount']), (8, 6))
        self.assertContains(self.client.get(self.url, {'batch': batch.pk}), '十二月审批单')
        self.assertFalse(m.StaffingApproval.objects.exists())
        self.confirm(batch)
        self.assertEqual(m.StaffingApproval.objects.get().headcount, 6)
        self.assertEqual(m.StaffingMeasurement.objects.get().department_id, m.StaffingApproval.objects.get().department_id)
        book = load_workbook(io.BytesIO(self.client.get(self.url, {'download': 1, 'month': str(period)}).content))
        book.active['F2'], book.active['L2'] = 90, 7
        self.assertContains(self.confirm(self.upload_book(book)), '已保存')
        self.assertEqual(m.StaffingMeasurement.objects.get().basis, '业务支持比例')
        self.assertEqual(m.StaffingApproval.objects.get().basis, '十二月审批单')
        self.assertEqual(m.StaffingApproval.objects.get().headcount, 7)

    def test_goal_group_approve_later_protect_inherited_values_and_stale_download(self):
        previous = m.Period.objects.create(month=date(2026, 11, 1))
        period = m.Period.objects.create(month=date(2026, 12, 1))
        unit = m.RevenueUnit.objects.create(name='销售组', parent=self.team)
        group, _ = m.StaffingDepartment.objects.update_or_create(revenue_unit=unit,
            defaults=dict(name=unit.name, team=self.team, group='销售部', method='revenue'))
        m.StaffingApproval.objects.create(period=previous, department=group, headcount=4, basis='十一月批复')
        def download():
            return load_workbook(io.BytesIO(self.client.get(self.url, {'download': 1, 'month': str(period)}).content))
        book = download()
        sheet = book.active
        self.assertEqual(sheet['L2'].value, 4)
        self.assertFalse(self.upload_book(book).metadata['preview'])
        sheet['L2'] = None
        self.assertFalse(self.upload_book(book).metadata['preview'])
        sheet['L2'] = 3
        self.assertIn('减编申请', self.upload_book(book).errors[0])
        sheet['L2'] = 5
        self.confirm(self.upload_book(book))
        self.assertEqual(m.StaffingApproval.objects.get(period=period).headcount, 5)
        self.assertFalse(m.StaffingMeasurement.objects.exists())
        sheet['L2'] = 6
        self.assertIn('重新下载', self.upload_book(book).errors[0])
        self.assertEqual(download().active['L2'].value, 5)
        self.assertEqual(m.StaffingApproval.objects.get(period=period).basis, '十一月批复')

    def test_approval_without_estimate_or_basis_accepts_zero(self):
        period = m.Period.objects.create(month=date(2026, 12, 1))
        row = [self.team.name, '支持部', '仅登记核定', str(period), *([''] * 7), 0]
        batch = self.upload([row])
        self.assertFalse(batch.errors)
        self.confirm(batch)
        self.assertEqual(m.StaffingApproval.objects.get().headcount, 0)
        self.assertFalse(m.StaffingMeasurement.objects.exists())

    def test_optional_inputs_preview_and_save_in_same_batch(self):
        period = m.Period.objects.create(month=date(2026, 12, 1))
        rows = [[self.team.name, '支持部门', '比例组', '2026-12', '比例法', 80, '10%'],
                [self.team.name, '支持部门', '工时组', period.month, '工时法', '', '', 320, 160, 1],
                [self.team.name, '支持部门', '仅登记组']]
        batch = self.upload(rows, percent_cell='J3')
        self.assertEqual(batch.errors, [])
        self.assertContains(self.client.get(self.url, {'batch': batch.pk}), '8 人')
        self.assertContains(self.client.get(self.url, {'batch': batch.pk}), '2 人')
        self.assertFalse(m.StaffingMeasurement.objects.exists())
        self.assertContains(self.confirm(batch), '已保存')
        self.assertEqual(set(m.StaffingMeasurement.objects.filter(period=period).values_list(
            'department__name', 'method')), {('比例组', 'ratio'), ('工时组', 'hours')})
        self.confirm(self.upload([rows[0][:3]]))
        saved = m.StaffingMeasurement.objects.get(department__name='比例组')
        self.assertEqual(saved.inputs['business_people'], '80')
        batch = self.upload([rows[0]])
        saved.basis = '经过更新'
        saved.save()
        self.confirm(batch)
        self.assertFalse(m.ImportBatch.objects.get(pk=batch.pk).committed)

    def test_goal_groups_and_closed_periods(self):
        period = m.Period.objects.create(month=date(2026, 12, 1))
        unit = m.RevenueUnit.objects.create(name='目标组', parent=self.team)
        m.StaffingDepartment.objects.update_or_create(revenue_unit=unit, defaults=dict(
            team=self.team, name=unit.name, group='业务部门', method='revenue'))
        row = [self.team.name, '业务部门', unit.name, '2026-12', '比例法', 80, 10]
        self.assertIn('目标倒推法', self.upload([row]).errors[0])
        self.assertContains(self.confirm(self.upload([row[:3]])), '已保存')
        row[2] = '另一个组'
        batch = self.upload([row])
        period.closed = True
        period.save()
        self.confirm(batch)
        self.assertFalse(m.StaffingDepartment.objects.filter(name=row[2]).exists())
        self.assertIn('已关账', self.upload([row]).errors[0])

    def test_month_scoped_prefills_and_closed_rows_can_be_left_in_place(self):
        period = m.Period.objects.create(month=date(2026, 11, 1))
        m.Period.objects.create(month=date(2026, 12, 1))
        group = m.StaffingDepartment.objects.create(team=self.team, group='支持部门', name='服务组')
        m.StaffingMeasurement.objects.create(department=group, period=period, method='ratio',
            inputs={'business_people': '20', 'support_ratio': '10.00'}, basis='十一月')
        unit = m.RevenueUnit.objects.create(name='销售目标组', parent=self.team)
        m.StaffingDepartment.objects.update_or_create(revenue_unit=unit, defaults=dict(
            team=self.team, name=unit.name, group='业务部门', method='revenue'))
        other = m.RevenueUnit.objects.create(name='其他团队', is_team=True)
        m.StaffingDepartment.objects.create(team=other, name='未授权组')
        period.closed = True
        period.save()
        for month, expected in [('2026-11', '比例法'), ('2026-12', None)]:
            book = load_workbook(io.BytesIO(self.client.get(self.url, {'download': 1, 'month': month}).content))
            rows = {r[2]: r for r in list(book.active.values)[1:] if r[2]}
            self.assertEqual(set(rows), {'服务组', '销售目标组'})
            self.assertEqual(rows['服务组'][4], expected)
            self.assertEqual(rows['销售目标组'][4], '目标倒推法')
            book.active.append([self.team.name, '支持部门', '追加组' + month])
            batch = self.upload_book(book)
            self.assertFalse(batch.errors)
            self.assertContains(self.confirm(batch), '已保存')
            m.StaffingDepartment.objects.get(name='追加组' + month).delete()
        self.assertEqual(m.StaffingMeasurement.objects.count(), 1)

    def test_incomplete_measurement_blocks_entire_batch(self):
        m.Period.objects.create(month=date(2026, 12, 1))
        batch = self.upload([[self.team.name, '支持部门', '可登记组'],
                             [self.team.name, '支持部门', '未填完整', '2026-12', '工时法']])
        self.assertTrue(batch.errors)
        self.confirm(batch)
        self.assertFalse(m.StaffingDepartment.objects.filter(team=self.team).exists())

    def test_register_then_reimport_and_export(self):
        row = [self.team.name, '支持部门', '测试组']
        batch = self.upload([row])
        self.assertFalse(batch.errors)
        self.assertFalse(m.StaffingDepartment.objects.filter(team=self.team).exists())
        self.assertContains(self.confirm(batch), '已保存')
        group = m.StaffingDepartment.objects.get(team=self.team)
        period = m.Period.objects.create(month=date(2026, 12, 1))
        other = m.StaffingDepartment.objects.create(name='其他组', team=self.team)
        m.StaffingRoster.objects.create(department=other, period=period, as_of=period.month)
        self.assertEqual(division_catalogue(period)[1][group.pk], '支持部门')
        self.assertFalse(m.StaffingRoster.objects.filter(department=group).exists())
        self.assertIsNone(group.revenue_unit_id)
        self.confirm(self.upload([row]))
        self.assertEqual(m.StaffingDepartment.objects.filter(team=self.team, name='测试组').count(), 1)
        response = self.client.get('/planning-upload/staffing_budget/?month=2026-12&download=1')
        book = load_workbook(io.BytesIO(response.content))
        self.assertIn(tuple(row + [str(group.pk)]), list(book['目录'].iter_rows(max_col=4, values_only=True)))
        self.assertTrue(any(cells[:3] == tuple(row) for cells in book['编制测算参数'].values))
        page = self.client.get('/headcount/planning/', {'month': '2026-12', 'division': group.group})
        self.assertContains(page, self.url)
        self.assertIn(group.pk, [r['id'] for r in page.context['staffing_dashboard']['departments']])

    def test_concurrent_registration_requires_new_preview(self):
        row = [self.team.name, '支持部门', '已有组']
        batch = self.upload([row])
        m.StaffingDepartment.objects.create(team=self.team, group=row[1], name=row[2])
        self.assertContains(self.confirm(batch), '重新上传并核对预览')
        batch.refresh_from_db()
        self.assertFalse(batch.committed)

    def test_blank_company_can_start_from_headcount_before_creating_a_period(self):
        company = m.Company.objects.create(name='首次登记公司')
        admin = get_user_model().objects.create_superuser('blank-directory-admin', password=None)
        m.CompanyMembership.objects.get_or_create(company=company, user=admin)
        self.client.force_login(admin)
        self.client.post('/companies/switch/', {'company': company.pk})
        self.assertRedirects(self.client.get('/headcount/planning/'), self.url)

    def test_invalid_rows_and_revoked_access_do_not_write(self):
        group = m.StaffingDepartment.objects.create(team=self.team, name='同名组', group='原部门')
        row = [self.team.name, '新部门', '待登记']
        batch = self.upload([row, [self.team.name, '新部门', group.name], ['未授权团队', '部门', '组'],
                             [self.team.name, group.group, '改名', group.pk]])
        self.assertTrue(batch.errors)
        self.confirm(batch)
        self.assertFalse(m.StaffingDepartment.objects.filter(name='待登记').exists())
        batch = self.upload([row])
        self.access.delete()
        self.confirm(batch)
        self.assertFalse(m.StaffingDepartment.objects.filter(name='待登记').exists())

    def test_one_team_choice_for_two_rows_and_explicit_group_move(self):
        self.user.is_superuser = True
        self.user.save()
        group = m.StaffingDepartment.objects.create(team=self.team, name='小猫组', group='旧部门')
        period = m.Period.objects.create(month=date(2026, 12, 1))
        roster = m.StaffingRoster.objects.create(department=group, period=period, as_of=period.month,
                                                first_organization='旧部门', positions={'专员': 2})
        batch = self.upload([['大团队', 'a部门', '小猫组'], ['大团队', 'b部门', '小羊组']])
        self.assertFalse(batch.errors)
        self.assertEqual(batch.metadata['unknown'], ['大团队'])
        response = self.client.post(self.url, {'batch': batch.pk, 'action': 'match', 'team_0': 'new'}, follow=True)
        self.assertContains(response, '保留原归属')
        self.assertFalse(m.RevenueUnit.objects.filter(name='大团队').exists())
        self.client.post(self.url, {'batch': batch.pk, 'choice_2': f'move-{group.pk}', 'date_2': ''})
        self.assertFalse(m.RevenueUnit.objects.filter(name='大团队').exists())
        self.client.post(self.url, {'batch': batch.pk, 'choice_2': f'move-{group.pk}', 'date_2': '2026-12-05'})
        group.refresh_from_db()
        self.assertEqual((group.team.name, group.group), ('大团队', 'a部门'))
        self.assertTrue(m.StaffingDepartment.objects.filter(team=group.team, name='小羊组').exists())
        self.assertEqual(division_catalogue(period, date(2026, 12, 4))[1][group.pk], '旧部门')
        self.assertEqual(division_catalogue(period, date(2026, 12, 5))[1][group.pk], 'a部门')
        roster.refresh_from_db()
        self.assertEqual(roster.positions, {'专员': 2})

    def test_directory_only_team_appears_in_targets_when_it_gains_a_goal(self):
        from workforce.planning_uploads import workbook_bytes

        self.user.is_superuser = True
        self.user.save()
        period = m.Period.objects.create(month=date(2026, 12, 1))
        batch = self.upload([['支持团队', '支持部', '工时组', '2026-12', '工时法', '', '', 320, 160, 100, '排班']])
        self.client.post(self.url, {'batch': batch.pk, 'action': 'match', 'team_0': 'new'})
        self.assertContains(self.confirm(batch), '已保存')
        team = m.RevenueUnit.objects.get(name='支持团队')
        page = self.client.get('/targets/', {'month': str(period)})
        shown = [r['unit'] for r in page.context['revenue_teams']]
        self.assertIn(self.team, shown)
        self.assertNotIn(team, shown)
        stale = self.client.get('/targets/', {'month': str(period), 'team': team.pk}, follow=True)
        self.assertEqual(stale.context['selected_revenue_team']['unit'], shown[0])

        def goal_sheets():
            return load_workbook(io.BytesIO(workbook_bytes(self.user, 'revenue_goals', period))).sheetnames

        sheet = f'{team.pk} {team.name}'
        self.assertNotIn(sheet, goal_sheets())
        m.RevenueGoal.objects.create(unit=team, period=period, value=0)
        self.assertIn(sheet, goal_sheets())
        self.assertEqual(self.client.get('/targets/', {'team': team.pk}).context['selected_revenue_team']['unit'], team)
        self.assertEqual(m.StaffingMeasurement.objects.get(department__team=team).method, 'hours')

    def test_match_alias_keep_group_and_reject_unprivileged_team_creation(self):
        g = m.StaffingDepartment.objects.create(team=self.team, name='小猫组', group='原部门')
        batch = self.upload([['现团队', 'a部门', g.name]])
        self.client.post(self.url, {'batch': batch.pk, 'action': 'match', 'team_0': 'new'})
        self.assertFalse(m.RevenueUnit.objects.filter(name='现团队').exists())
        self.client.post(self.url, {'batch': batch.pk, 'action': 'match', 'team_0': str(self.team.pk)})
        self.client.post(self.url, {'batch': batch.pk, 'choice_2': f'keep-{g.pk}'})
        batch.refresh_from_db()
        self.assertTrue(batch.committed)
        g.refresh_from_db()
        self.assertEqual(g.group, '原部门')

    def test_old_rejected_upload_can_be_matched_without_reupload(self):
        batch = m.ImportBatch.objects.create(owner=self.user, kind='staffing_directory', filename='旧名单.xlsx',
            rows=[{'团队': '大团队', '部门/事业部': 'a部门', '业务组': '小羊组', '_row': 4}],
            metadata={'preview': []}, errors=['第4行：请选择可填写团队中的名称。'])
        self.assertContains(self.client.get(self.url, {'batch': batch.pk}), '核对小组归属')
        self.client.post(self.url, {'batch': batch.pk, 'action': 'match', 'team_0': str(self.team.pk)})
        self.assertFalse(m.StaffingDepartment.objects.filter(team=self.team, name='小羊组').exists())
        self.assertContains(self.confirm(batch), '已保存')
        self.assertTrue(m.StaffingDepartment.objects.filter(team=self.team, name='小羊组').exists())
