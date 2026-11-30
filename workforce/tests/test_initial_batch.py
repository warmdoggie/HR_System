import io
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook

from workforce import importing, models, reports
from workforce.services import commit_import


def workbook(sheet_name, headers, rows, leading_rows=None):
    book = Workbook()
    book.active.title = '使用说明'
    book.active.append(['请填写业务数据'])
    sheet = book.create_sheet(sheet_name)
    for row in leading_rows or []:
        sheet.append(row)
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    output = io.BytesIO()
    book.save(output)
    return SimpleUploadedFile('中文业务表.xlsx', output.getvalue())


class FirstBatchTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser('owner', password='Owner-Test-928!')
        self.org = models.Organization.objects.create(code='EC', name='国际站运营部')
        self.period = models.Period.objects.create(month=date(2026, 10, 1))

    def preview(self, kind, upload):
        self.assertTrue(hasattr(importing, 'preview_workbook'), '尚未支持中文工作簿的分表导入')
        return importing.preview_workbook(self.owner, upload, kind, self.period)

    def person(self, number='E01', **values):
        employee = models.Employee.objects.create(number=number, name='员工'+number)
        return models.Assignment.objects.create(employee=employee, organization=self.org, period=self.period,
                                                position='运营', grade='L2', **values)

    def test_average_headcount_and_fte_have_separate_denominators(self):
        self.assertTrue(hasattr(models.Assignment, 'at_start'), '缺少月初、月末在册口径')
        self.person(at_start=True, at_end=True, on_duty_days=10, required_days=20)
        self.person('E02', at_start=False, at_end=True, on_duty_days=20, required_days=20)
        self.person('E03', at_start=True, at_end=False, on_duty_days=5, required_days=20)
        models.Output.objects.create(organization=self.org, period=self.period, business='国际站', revenue=20000)
        result = reports.summary([self.org], self.period)
        self.assertEqual(result['people'], 2)
        self.assertEqual(result['average'], Decimal('2'))
        self.assertEqual(result['fte'], Decimal('1.75'))
        self.assertEqual(result['per_capita'], Decimal('10000'))

    def test_unknown_opening_headcount_never_falls_back_to_fte(self):
        self.person(average_fte=1)
        models.Output.objects.create(organization=self.org, period=self.period, business='国际站', revenue=10000)
        result = reports.summary([self.org], self.period)
        self.assertIsNone(result['average'])
        self.assertIsNone(result['per_capita'])

    def test_dictionary_contains_thirteen_metrics_and_ten_cost_categories(self):
        self.assertTrue(hasattr(models, 'MetricDefinition'), '缺少前置指标字典')
        self.assertEqual(models.MetricDefinition.objects.filter(version='V1.0').count(), 13)
        self.assertEqual(models.CostCategory.objects.count(), 10)
        self.assertTrue(models.CostItem.objects.filter(code='2-01', name='养老保险（企业）').exists())
        self.assertTrue(models.CostItem.objects.filter(code='7-1', name='渠道费').exists())

    def test_original_headcount_sheet_import_keeps_versions_and_draft_does_not_replace_active(self):
        headers = ['版本号','期间','组织编码','组织名称','岗位编码','岗位名称','职级','编制数','在编数','缺口','编制达成率','测算方法','状态','备注']
        def upload(version, count, status='生效'):
            return workbook('编制台账模板', headers, [[version,'2026-10','EC',self.org.name,'POS-1','运营','L2',count,0,'=H2-I2','=I2/H2','目标倒推法',status,'批准依据']])
        first = self.preview('headcount', upload('V1', 2))
        self.assertFalse(first['errors'])
        self.assertEqual(models.Plan.objects.count(), 0)
        commit_import(self.owner, first['batch_id'])
        commit_import(self.owner, self.preview('headcount', upload('V2', 3))['batch_id'])
        plan = models.Plan.objects.get()
        self.assertEqual((plan.version, plan.headcount), ('V2', 3))
        self.assertEqual(models.PlanVersion.objects.filter(plan=plan).count(), 2)
        changed_old = self.preview('headcount', upload('V1', 9))
        self.assertTrue(changed_old['errors'])
        draft = self.preview('headcount', upload('V3', 4, '审批中'))
        commit_import(self.owner, draft['batch_id'])
        plan.refresh_from_db()
        self.assertEqual((plan.version, plan.headcount), ('V2', 3))

    def test_original_cost_sheet_reimport_replaces_balance_with_traceable_adjustment(self):
        assignment = self.person()
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        def upload(amount, employee='E01', name=None):
            return workbook('人工成本明细导入模板', headers, [['2026-10','EC',employee,name or assignment.employee.name,'2-00','单位社保',amount,'社保账单','否','B20261001','企业承担']])
        first = self.preview('cost', upload('1800'))
        self.assertFalse(first['errors'])
        self.assertEqual(models.CostLine.objects.count(), 0)
        self.assertEqual(commit_import(self.owner, first['batch_id']), 1)
        again = self.preview('cost', upload('1800'))
        self.assertEqual(again['duplicates'], 1)
        self.assertEqual(commit_import(self.owner, again['batch_id']), 0)
        changed = self.preview('cost', upload('1900'))
        self.assertEqual(changed['updates'], 1)
        commit_import(self.owner, changed['batch_id'])
        self.assertEqual(reports.summary([self.org], self.period)['cost'], Decimal('1900'))
        self.assertEqual(list(models.CostLine.objects.order_by('pk').values_list('amount', flat=True)), [Decimal('1800'), Decimal('100')])

    def test_native_import_is_atomic_and_rechecks_stale_preview_and_closed_month(self):
        employee = self.person().employee
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        def upload(amount, extra=False):
            rows = [['2026-10','EC','E01',employee.name,'1-1-01','基本工资',amount,'工资表','否','B01','']]
            if extra:
                rows.append(['2026-10','EC','404','不存在','1-1-01','基本工资',100,'工资表','否','B01',''])
            return workbook('人工成本明细导入模板', headers, rows)
        bad = self.preview('cost', upload(1000, True))
        self.assertTrue(bad['errors'])
        with self.assertRaises(ValidationError):
            commit_import(self.owner, bad['batch_id'])
        stale = self.preview('cost', upload(1100))
        commit_import(self.owner, self.preview('cost', upload(1200))['batch_id'])
        with self.assertRaisesMessage(ValidationError, '重新预览'):
            commit_import(self.owner, stale['batch_id'])
        pending = self.preview('cost', upload(1300))
        self.period.closed = True
        self.period.save()
        with self.assertRaises(ValidationError):
            commit_import(self.owner, pending['batch_id'])
        self.assertEqual(reports.total(models.CostLine.objects.all()), Decimal('1200'))

    def test_people_import_creates_snapshots_and_reports_unknown_employees_in_cost(self):
        headers = ['期间','组织编码','工号','姓名','岗位名称','职级','月初在册','月末在册','是否计入编制','在岗工作日','应出勤工作日']
        result = self.preview('people', workbook('人员月度快照', headers, [['2026-10','EC','E01','林晓','运营','L2','否','是','是',10,20]]))
        self.assertFalse(result['errors'])
        commit_import(self.owner, result['batch_id'])
        assignment = models.Assignment.objects.get()
        self.assertEqual(assignment.employee.name, '林晓')
        self.assertEqual(reports.summary([self.org], self.period)['average'], Decimal('.5'))

    def test_monthly_budget_import_versions_are_bound_to_approved_headcount(self):
        plan = models.Plan.objects.create(organization=self.org, period=self.period, position='运营', grade='L2', headcount=2, approved=True, version='HC1', basis='批准')
        headers = ['期间','组织编码','岗位名称','职级','编制版本','预算版本','批准月度预算','状态','备注']
        def upload(version, amount, hc='HC1'):
            return workbook('批准月度预算', headers, [['2026-10','EC','运营','L2',hc,version,amount,'生效','批准单']])
        self.assertTrue(self.preview('budget', upload('B1',10000,'wrong'))['errors'])
        commit_import(self.owner, self.preview('budget', upload('B1',10000))['batch_id'])
        commit_import(self.owner, self.preview('budget', upload('B2',12000))['batch_id'])
        self.assertEqual(models.Budget.objects.get().amount, Decimal('12000'))
        self.assertEqual(models.BudgetVersion.objects.filter(budget__plan=plan).count(), 2)

    def test_annual_reference_does_not_become_monthly_approved_budget(self):
        headers = ['组织名称','岗位名称','职级','编制数','现有在编','月薪酬标准','社保公积金费率','年度薪酬预算','福利预算','招聘预算','年度合计']
        upload = workbook('人员预算测算表', headers, [[self.org.name,'运营','L2',2,1,9000,.285,277560,10000,2000,289560]],
                          leading_rows=[['人员预算测算表（年度 V1.0）'],['社保公积金综合企业费率',.285]])
        result = self.preview('annual', upload)
        self.assertFalse(result['errors'])
        with self.assertRaises(ValidationError):
            commit_import(self.owner, result['batch_id'])
        self.assertFalse(models.Budget.objects.exists())
        self.assertFalse(models.AnnualEstimate.objects.exists())
        self.assertEqual(result['total'], Decimal('289560'))

    def test_hrbp_cannot_import_other_org_and_error_download_is_available(self):
        bp = get_user_model().objects.create_user('bp')
        models.Access.objects.create(user=bp, organization=self.org, salary=False)
        self.client.force_login(bp)
        upload = workbook('人工成本明细导入模板', ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注'],
                          [['2026-10','OTHER','404','未知','1-1-01','基本工资',100,'工资表','否','B1','']])
        self.assertEqual(self.client.post('/imports/', {'kind':'cost','file':upload}).status_code, 403)

    def test_nonempty_row_with_missing_period_and_org_blocks_whole_batch(self):
        assignment = self.person()
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        upload = workbook('人工成本明细导入模板', headers, [
            ['2026-10','EC','E01',assignment.employee.name,'1-1-01','基本工资',100,'工资表','否','B1',''],
            ['','','E01',assignment.employee.name,'1-1-01','基本工资',999,'工资表','否','B1',''],
        ])
        result = self.preview('cost',upload)
        self.assertEqual(result['errors'][0]['row'],3)
        with self.assertRaises(ValidationError):
            commit_import(self.owner,result['batch_id'])
        self.assertFalse(models.CostLine.objects.exists())

    def test_missing_organization_roster_keeps_aggregate_denominator_unknown(self):
        self.person(at_start=True,at_end=True,on_duty_days=20,required_days=20)
        other = models.Organization.objects.create(code='B',name='另一部门')
        for org in [self.org,other]:
            models.Output.objects.create(organization=org,period=self.period,business='收入',revenue=1000)
        result = reports.summary([self.org,other],self.period)
        for key in ['people','average','fte','per_capita','per_cost']:
            self.assertIsNone(result[key],key)

    def test_reduction_requires_reason_and_error_report_keeps_original_sheet_row(self):
        assignment = self.person()
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        def upload(amount,note=''):
            return workbook('人工成本明细导入模板',headers,[['2026-10','EC','E01',assignment.employee.name,'1-1-01','基本工资',amount,'工资表','否','B1',note]])
        commit_import(self.owner,self.preview('cost',upload(100))['batch_id'])
        invalid = self.preview('cost',upload(90))
        self.assertIn('负向更正',invalid['errors'][0]['message'])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f'/imports/?batch={invalid["batch_id"]}'),'下载错误报告')
        response = self.client.get(f'/imports/{invalid["batch_id"]}/errors/')
        self.assertEqual(response.status_code,200)
        self.assertIn('人工成本明细导入模板,2,',response.content.decode('utf-8-sig'))
        self.assertNotIn('\ufeff',response.content.decode('utf-8-sig'))
        commit_import(self.owner,self.preview('cost',upload(90,'更正工资计算错误'))['batch_id'])
        self.assertEqual(list(models.CostLine.objects.order_by('pk').values_list('amount',flat=True)),[Decimal(100),Decimal(-10)])

    def test_unknown_org_error_can_be_viewed_but_revoked_salary_preview_cannot(self):
        headers = ['期间','组织编码','工号','姓名','岗位名称','职级','月初在册','月末在册','是否计入编制','在岗工作日','应出勤工作日']
        result = self.preview('people',workbook('人员月度快照',headers,[['2026-10','BAD','E01','林晓','运营','L2','是','是','是',20,20]]))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f'/imports/?kind=people&batch={result["batch_id"]}'),'组织不存在')
        bp = get_user_model().objects.create_user('scope-bp')
        access = models.Access.objects.create(user=bp,organization=self.org,salary=False)
        upload = workbook('人员月度快照',headers,[['2026-10','EC','E01','林晓','运营','L2','是','是','是',20,20]])
        result = importing.preview_workbook(bp,upload,'people',self.period)
        access.delete()
        self.client.force_login(bp)
        self.assertEqual(self.client.get(f'/imports/?kind=people&batch={result["batch_id"]}').status_code,403)
        with self.assertRaises(PermissionDenied):
            commit_import(bp,result['batch_id'])
        self.assertFalse(models.Employee.objects.exists())

    def test_period_with_data_and_closed_period_cannot_be_renamed(self):
        self.person()
        self.period.month = date(2026,9,1)
        with self.assertRaises(ValidationError):
            self.period.full_clean()
        closed = models.Period.objects.create(month=date(2026,8,1),closed=True)
        closed.month = date(2026,7,1)
        with self.assertRaises(ValidationError):
            closed.full_clean()

    def test_headcount_change_requires_budget_reconfirmation(self):
        plan = models.Plan.objects.create(organization=self.org,period=self.period,position='运营',grade='L2',headcount=2,approved=True,version='HC1',basis='批准')
        budget = models.Budget.objects.create(plan=plan,amount=10000,version='B1')
        models.BudgetVersion.objects.create(budget=budget,version='B1',amount=10000,headcount_version='HC1',basis='批准')
        plan.version = 'HC2'
        plan.headcount = 3
        plan.save()
        self.assertIsNone(reports.summary([self.org],self.period)['budget'])
        with self.assertRaises(ValidationError):
            budget.full_clean()
        budget.version = 'B2'
        budget.full_clean()
        budget.save()
        self.assertEqual(budget.headcount_version,'HC2')

    def test_original_template_formula_tail_is_skipped_and_annual_formula_is_recomputed(self):
        headers = ['版本号','期间','组织编码','组织名称','岗位编码','岗位名称','职级','编制数','在编数','缺口','编制达成率','测算方法','状态','备注']
        upload = workbook('编制台账模板',headers,[['V1','2026-10','EC',self.org.name,'P','运营','L2',2,1,'=H2-I2','=I2/H2','比例法','生效','批准'],['','','','','','','','','','=H3-I3','=I3/H3','','','']])
        result = self.preview('headcount',upload)
        self.assertFalse(result['errors'])
        self.assertEqual(result['valid'],1)
        headers = ['组织名称','岗位名称','职级','编制数','现有在编','月薪酬标准','社保公积金费率','年度薪酬预算','福利预算','招聘预算','年度合计']
        upload = workbook('人员预算测算表',headers,[[self.org.name,'运营','L2',2,1,9000,'=$B$2','=D4*F4*(1+G4)*12',10000,2000,'=H4+I4+J4']],leading_rows=[['年度测算'],['综合费率',.285]])
        result = self.preview('annual',upload)
        self.assertFalse(result['errors'])
        with self.assertRaises(ValidationError):
            commit_import(self.owner,result['batch_id'])
        self.assertEqual(result['total'],Decimal('289560'))
        self.assertFalse(models.AnnualEstimate.objects.exists())
        self.assertFalse(models.Budget.objects.exists())

    def test_native_salary_batch_cannot_be_viewed_as_people_after_revocation(self):
        assignment = self.person()
        bp = get_user_model().objects.create_user('salary-bp')
        access = models.Access.objects.create(user=bp,organization=self.org,salary=True)
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        upload = workbook('人工成本明细导入模板',headers,[['2026-10','EC','E01',assignment.employee.name,'1-1-01','基本工资',100,'工资表','否','B1','']])
        result = importing.preview_workbook(bp,upload,'cost',self.period)
        self.assertFalse(result['errors'])
        self.assertEqual(models.ImportBatch.objects.get(pk=result['batch_id']).metadata['authorized_org_ids'],[self.org.pk])
        access.salary = False
        access.save()
        self.client.force_login(bp)
        self.assertEqual(self.client.get(f'/imports/?kind=people&batch={result["batch_id"]}').status_code,403)
        self.assertEqual(self.client.get(f'/imports/{result["batch_id"]}/errors/').status_code,403)
        with self.assertRaises(PermissionDenied):
            commit_import(bp,result['batch_id'])

    def test_annual_name_lookup_records_authorization_and_cost_requires_org_code(self):
        bp = get_user_model().objects.create_user('annual-bp')
        access = models.Access.objects.create(user=bp,organization=self.org,salary=True)
        headers = ['组织名称','岗位名称','职级','编制数','现有在编','月薪酬标准','社保公积金费率','年度薪酬预算','福利预算','招聘预算','年度合计']
        upload = workbook('人员预算测算表',headers,[[self.org.name,'运营','L2',2,1,9000,.285,277560,10000,2000,289560]])
        result = importing.preview_workbook(bp,upload,'annual',self.period)
        self.assertFalse(result['errors'])
        access.delete()
        self.client.force_login(bp)
        self.assertEqual(self.client.get(f'/imports/?kind=people&batch={result["batch_id"]}').status_code,403)
        headers = ['期间','组织编码','组织名称','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        upload = workbook('人工成本明细导入模板',headers,[['2026-10','',self.org.name,'E01','林晓','1-1-01','基本工资',100,'工资表','否','B1','']])
        self.assertIn('组织编码不能为空',self.preview('cost',upload)['errors'][0]['message'])

    def test_original_total_rows_and_collective_shared_cost_are_explicitly_handled(self):
        headers = ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']
        upload = workbook('人工成本明细导入模板',headers,[['2026-10','EC','','车间-集体','10-1','厂房水电折旧分摊',26800,'财务凭证','是','B1','按人数比分摊至车间'],['合计','','','','','','=SUM(G2:G2)','','','','']])
        result = self.preview('cost',upload)
        self.assertFalse(result['errors'])
        self.assertEqual(result['valid'],1)
        self.assertEqual(models.ImportBatch.objects.get(pk=result['batch_id']).metadata['skipped_totals'],1)
        commit_import(self.owner,result['batch_id'])
        self.assertIsNone(models.CostLine.objects.get().employee_id)
        self.assertEqual(reports.summary([self.org],self.period)['unallocated'],26800)

    def test_original_annual_global_rate_formula_and_total_row(self):
        headers = ['组织名称','岗位名称','职级','编制数','现有在编','月薪酬标准','社保公积金费率','年度薪酬预算','福利预算','招聘预算','年度合计']
        upload = workbook('人员预算测算表',headers,[[self.org.name,'运营','L2',2,1,9000,'=IF($B$2="","",$B$2)','=ROUND(D4*F4*(1+$B$2)*12,2)',10000,2000,'=H4+I4+J4'],['合计','','','','','','','=SUM(H4:H4)','=SUM(I4:I4)','=SUM(J4:J4)','=SUM(K4:K4)']],leading_rows=[['年度测算'],['企业费率',.285]])
        result = self.preview('annual',upload)
        self.assertFalse(result['errors'])
        self.assertEqual(result['valid'],1)
        with self.assertRaises(ValidationError):
            commit_import(self.owner,result['batch_id'])
        self.assertEqual(result['total'],289560)
        self.assertFalse(models.AnnualEstimate.objects.exists())

    def test_people_template_prefills_only_authorized_snapshots_without_fabricating_flags(self):
        from openpyxl import load_workbook
        self.person()
        other = models.Organization.objects.create(code='PRIVATE',name='未授权部门')
        employee = models.Employee.objects.create(number='SECRET',name='不可见员工')
        models.Assignment.objects.create(employee=employee,period=self.period,organization=other,position='岗位',grade='L1')
        bp = get_user_model().objects.create_user('template-bp')
        models.Access.objects.create(user=bp,organization=self.org,salary=False)
        self.client.force_login(bp)
        response = self.client.get('/imports/template/?kind=people&month=2026-10')
        self.assertEqual(response.status_code,200)
        book = load_workbook(io.BytesIO(response.content),read_only=True)
        rows = list(book['人员月度快照'].values)
        book.close()
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[1][2],'E01')
        self.assertIsNone(rows[1][6])
        self.assertIsNone(rows[1][7])

    def test_closing_headcount_can_be_known_while_monthly_average_is_pending(self):
        self.person(at_start=None,at_end=True)
        result = reports.summary([self.org],self.period)
        self.assertEqual(result['people'],1)
        self.assertIsNone(result['average'])

    def test_annual_estimate_matches_excel_round_half_up(self):
        headers = ['组织名称','岗位名称','职级','编制数','现有在编','月薪酬标准','社保公积金费率','年度薪酬预算','福利预算','招聘预算','年度合计']
        upload = workbook('人员预算测算表',headers,[[self.org.name,'运营','L2',1,1,.01,.375,.17,0,0,.17]])
        result = self.preview('annual',upload)
        self.assertFalse(result['errors'])
        with self.assertRaises(ValidationError):
            commit_import(self.owner,result['batch_id'])
        self.assertEqual(result['total'],Decimal('.17'))
        self.assertFalse(models.AnnualEstimate.objects.exists())

    def test_legacy_csv_template_has_exactly_one_bom_and_roundtrips(self):
        import csv
        from workforce.services import IMPORT_COLUMNS
        self.client.force_login(self.owner)
        response = self.client.get('/imports/template/?kind=legacy')
        decoded = response.content.decode('utf-8-sig')
        self.assertNotIn('\ufeff',decoded)
        self.assertEqual(next(csv.reader(io.StringIO(decoded))),IMPORT_COLUMNS)
