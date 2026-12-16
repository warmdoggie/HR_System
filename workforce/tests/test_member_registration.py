from datetime import date
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import load_workbook

from workforce import models as m
from workforce.workbook_styles import INPUT_FILL, REFERENCE_FILL


class MemberRegistrationTests(TestCase):
    url = '/headcount/member-import/'
    day = '2026-11-12'

    def setUp(self):
        self.user = get_user_model().objects.create_superuser('roster-owner')
        self.client.force_login(self.user)
        self.period = m.Period.objects.create(month=date(2026, 11, 1))
        self.groups = []
        for name in ['团队甲', '团队乙']:
            team = m.RevenueUnit.objects.create(name=name, is_team=True)
            self.groups.append(m.StaffingDepartment.objects.create(team=team, group='支持部门', name='同名组'))
        response = self.client.get(self.url, {'download': '1', 'date': self.day})
        self.book = load_workbook(BytesIO(response.content))
        self.paths = [row[0] for row in self.book['小组目录'].values if '同名组' in row[0]]

    def upload(self, rows):
        sheet = self.book.active
        first_empty = next((line for line, values in enumerate(sheet.values, 1) if not any(values)),
                           sheet.max_row + 1)
        for line, row in enumerate(rows, first_empty):
            for column, value in enumerate(row, 1):
                sheet.cell(line, column, value)
        out = BytesIO()
        self.book.save(out)
        return self.client.post(self.url, {'date': self.day, 'file': SimpleUploadedFile('成员.xlsx', out.getvalue())})

    def confirm(self, batch):
        return self.client.post(self.url, {'batch': batch.pk}, follow=True)

    def test_group_paths_preview_confirm_and_retry(self):
        response = self.upload([[self.paths[0], '甲员工'], [self.paths[1], '乙员工', '专员', '0012', 'L2']])
        batch = response.context['batch']
        self.assertContains(response, '确认登记')
        self.assertFalse(m.StaffingMember.objects.exists())
        self.assertContains(self.confirm(batch), '已登记')
        self.confirm(batch)
        again = self.upload([])
        self.assertContains(again, '跳过')
        self.assertEqual(list(m.StaffingMember.objects.order_by('roster__department_id').values_list(
            'roster__department_id', 'name', 'employee_number')), [
            (self.groups[0].pk, '甲员工', ''), (self.groups[1].pk, '乙员工', '0012')])
        self.assertEqual(m.StaffingRosterDay.objects.filter(day=self.day).count(), 2)
        self.assertEqual(m.StaffingRoster.objects.get(department=self.groups[1]).positions, {'专员': 1})

    def test_download_existing_members_by_date_and_append_without_duplicate(self):
        self.confirm(self.upload([[self.paths[0], '成员甲', '专员', '001', 'L1'],
                                  [self.paths[1], '成员乙', '主管', '002', 'L2']]).context['batch'])
        def download(day):
            return load_workbook(BytesIO(self.client.get(self.url, {'date': day, 'download': '1'}).content))
        historical = download('2026-11-11').active
        self.assertFalse(any(value for row in historical.iter_rows(min_row=2, values_only=True) for value in row))
        self.assertEqual(historical['F2'].fill.fgColor, INPUT_FILL.fgColor)
        self.book = download('2026-11-13')
        self.assertEqual(self.book.active['A2'].fill.fgColor, REFERENCE_FILL.fgColor)
        self.assertEqual(self.book.active['F2'].fill.fgColor, INPUT_FILL.fgColor)
        self.assertEqual([r[:5] for r in list(self.book.active.values)[1:]], [
            (self.paths[0], '成员甲', '专员', '001', 'L1'), (self.paths[1], '成员乙', '主管', '002', 'L2')])
        self.day = '2026-11-13'
        self.assertEqual(len(self.upload([]).context['skipped']), 2)
        batch = self.upload([[self.paths[0], '成员丙']]).context['batch']
        self.assertContains(self.confirm(batch), '已登记 1 名')
        self.assertEqual(m.StaffingMember.objects.count(), 3)
        self.user.is_superuser = False
        self.user.save()
        m.RevenueTeamAccess.objects.create(user=self.user, team=self.groups[0].team)
        self.assertEqual({r[1] for r in list(download(self.day).active.values)[1:]}, {'成员甲', '成员丙'})

    def test_download_prefills_editable_levels_and_upload_updates_them(self):
        sheet = self.book.active
        self.assertFalse(any(value for row in sheet.iter_rows(min_row=2, values_only=True) for value in row))
        self.assertFalse(sheet.protection.sheet)
        self.assertEqual(sheet['F2'].fill.fgColor, INPUT_FILL.fgColor)
        self.confirm(self.upload([[self.paths[0], '已有员工', '专员', '001', 'L2', 'P2']]).context['batch'])
        response = self.client.get(self.url, {'date': self.day, 'download': '1'})
        self.book = load_workbook(BytesIO(response.content))
        sheet = self.book.active
        self.assertEqual(sheet['E2'].value, 'L2')
        self.assertEqual(sheet['F2'].value, 'P2')
        self.assertEqual(sheet['E2'].fill.fgColor, INPUT_FILL.fgColor)
        self.assertEqual(sheet['F2'].fill.fgColor, INPUT_FILL.fgColor)
        sheet['B2'] = '改姓名'
        rejected = self.upload([])
        self.assertContains(rejected, '请保留灰色列')
        sheet['B2'] = '已有员工'
        sheet['E2'] = 'L3'
        sheet['F2'] = 'P3'
        preview = self.upload([
            [self.paths[0], '新员工', '主管', '002', 'L3', 'P3'],
        ])
        self.assertContains(preview, '更新 1 人')
        self.assertEqual(m.StaffingMember.objects.get(name='已有员工').salary_grade, 'P2')
        self.assertContains(self.confirm(preview.context['batch']), '已更新 1 名')
        updated = m.StaffingMember.objects.get(name='已有员工')
        self.assertEqual((updated.business_level, updated.salary_grade), ('L3', 'P3'))
        self.assertEqual(m.StaffingMember.objects.get(name='新员工').salary_grade, 'P3')
        self.assertContains(self.upload([]), '已有更新，请重新下载')

    def test_invalid_row_blocks_entire_batch(self):
        response = self.upload([[self.paths[0], '员工甲'], ['不存在 / 的 / 小组', '员工乙']])
        self.assertContains(response, '第3行')
        self.assertNotContains(response, '确认登记</button>')
        self.assertFalse(m.StaffingMember.objects.exists())

    def test_member_grade_groups_headcount_for_budget_without_using_business_level(self):
        batch = self.upload([[self.paths[0], '员工甲', '专员', '001', 'L2', 'P2'],
                             [self.paths[0], '员工乙', '专员', '002', 'L2', 'P3']]).context['batch']
        self.assertContains(self.confirm(batch), '已登记 2 名')
        response = self.client.get('/planning-upload/staffing_budget/', {
            'source': 'budgets', 'month': str(self.period), 'download': '1', 'from_roster': '1',
        })
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(response.content))
        sheet = book['人员预算']
        rows = [row for row in sheet.iter_rows(min_row=3, values_only=True) if row[6] == '专员']
        self.assertEqual({(row[7], row[8], row[10]) for row in rows}, {('P2', 1, None), ('P3', 1, None)})

    def test_import_builds_basic_profile_and_lists_conflict_for_review(self):
        prior = m.Employee.objects.create(number='0010', name='员工甲')
        other = m.Employee.objects.create(number='0011', name='另一人')
        self.confirm(self.upload([[self.paths[0], '员工甲', '运营', '0010'],
                                  [self.paths[0], '员工乙', '专员', '0011'],
                                  [self.paths[1], '员工丙', '助理', '0012']]).context['batch'])
        self.assertEqual(m.StaffingMember.objects.get(name='员工甲').employee_id, prior.pk)
        self.assertIsNone(m.StaffingMember.objects.get(name='员工乙').employee_id)
        self.assertEqual(m.Employee.objects.get(number='0012').staffing_members.get().name, '员工丙')
        self.assertFalse(other.staffing_members.exists())
        page = self.client.get('/employees/', {'month': '2026-11', 'q': '员工'})
        for label in ('员工甲', '员工乙', '员工丙', '待核对', '办理异动'):
            self.assertContains(page, label)

    def test_group_with_only_position_totals_requires_matching_baseline(self):
        roster = m.StaffingRoster.objects.create(period=self.period, department=self.groups[0],
            as_of=self.period.month, positions={'专员': 2}, source='岗位汇总')
        response = self.upload([[self.paths[0], '员工甲', '专员']])
        self.assertContains(response, '请一次补齐该组人员')
        self.assertFalse(m.StaffingMember.objects.exists())
        batch = self.upload([[self.paths[0], '员工乙', '专员']]).context['batch']
        self.confirm(batch)
        roster.refresh_from_db()
        self.assertTrue(roster.people_initialized)
        self.assertEqual(roster.positions, {'专员': 2})
        self.assertEqual(roster.members.count(), 2)
        self.assertFalse(roster.days.get(day=self.period.month).people_initialized)

    def test_stale_preview_cannot_partially_add_another_member(self):
        batch = self.upload([[self.paths[0], '员工甲'], [self.paths[1], '员工乙']]).context['batch']
        self.client.post('/headcount/people/', {'action': 'register', 'period': self.period.pk,
            'department': self.groups[0].pk, 'name': '员工甲', 'effective_on': self.day})
        self.assertContains(self.confirm(batch), '重新上传核对')
        self.assertEqual(list(m.StaffingMember.objects.values_list('name', flat=True)), ['员工甲'])

    def test_changes_after_preview_or_loss_of_access_block_commit(self):
        batch = self.upload([[self.paths[0], '员工甲'], [self.paths[1], '员工乙']]).context['batch']
        self.user.is_superuser = False
        self.user.save()
        m.RevenueTeamAccess.objects.create(user=self.user, team=self.groups[0].team)
        self.confirm(batch)
        self.assertFalse(m.StaffingMember.objects.exists())
        self.user.is_superuser = True
        self.user.save()
        self.period.closed = True
        self.period.save()
        self.confirm(batch)
        self.assertFalse(m.StaffingMember.objects.exists())
