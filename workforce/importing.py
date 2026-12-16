import csv
import io
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Sum
from openpyxl import load_workbook

from . import models as m
from . import cost_workbooks
from .services import organizations, open_period, employee_in_organization


TEMPLATES = {
    'headcount': ('编制台账模板', ['版本号','期间','组织编码','组织名称','岗位编码','岗位名称','职级','编制数','测算方法','状态','备注']),
    'people': ('人员月度快照', ['期间','组织编码','工号','姓名','岗位名称','职级','月初在册','月末在册','是否计入编制','在岗工作日','应出勤工作日']),
    'cost': ('人工成本明细导入模板', ['期间','组织编码','工号','姓名','科目编码','科目名称','金额','数据来源','是否分摊','批次号','备注']),
    'budget': ('批准月度预算', ['期间','组织编码','岗位名称','职级','编制版本','预算版本','批准月度预算','状态','备注']),
    'annual': ('人员预算测算表', ['组织名称','岗位名称','职级','编制数','现有在编','月薪酬标准','社保公积金费率','年度薪酬预算','福利预算','招聘预算','年度合计']),
}
LABELS = {'headcount':'编制台账', 'people':'人员月度快照', 'cost':'人工成本明细', 'budget':'批准月度预算', 'annual':'年度预算测算参考'}


def text(value):
    return str(value).strip() if value is not None else ''


def number(value, label, integer=False):
    try:
        result = Decimal(text(value))
        if not result.is_finite() or abs(result) >= Decimal('100000000000000'):
            raise InvalidOperation
        if integer and (result != result.to_integral_value() or result < 0 or result > 1000000):
            raise InvalidOperation
        if result != result.quantize(Decimal('.01')):
            raise InvalidOperation
        return int(result) if integer else result
    except (InvalidOperation, ValueError):
        raise ValidationError(f'{label}须为有效数值（金额最多两位小数、人数为非负整数）。')


def boolean(value, label):
    if text(value) not in ['是', '否']:
        raise ValidationError(f'{label}请填写“是”或“否”。')
    return text(value) == '是'


def read_upload(upload, kind):
    if kind not in TEMPLATES:
        raise ValidationError('请选择有效的数据类型。')
    if upload.size > 5 * 1024 * 1024:
        raise ValidationError('文件不能超过5MB。')
    required = TEMPLATES[kind][1]
    wide_headers = None
    if upload.name.lower().endswith('.csv'):
        try:
            reader = csv.DictReader(io.StringIO(upload.read().decode('utf-8-sig')))
            if kind == 'cost' and cost_workbooks.is_wide(reader.fieldnames or []):
                wide_headers = reader.fieldnames
            if len(reader.fieldnames or []) != len(set(reader.fieldnames or [])):
                raise ValidationError('表头有重复列，请修正。')
            if wide_headers is None and not set(required).issubset(reader.fieldnames or []):
                raise ValidationError('中文表头不完整，请下载对应类型的模板。')
            rows = [dict(row, _row=index, _sheet='CSV') for index, row in enumerate(reader, 2) if any(row.values())]
        except UnicodeDecodeError:
            raise ValidationError('CSV请另存为UTF-8编码。')
    elif upload.name.lower().endswith('.xlsx'):
        try:
            with ZipFile(upload) as archive:
                if sum(info.file_size for info in archive.infolist()) > 30 * 1024 * 1024:
                    raise ValidationError('工作簿解压后过大，请拆分导入。')
            upload.seek(0)
            book = load_workbook(upload, read_only=True, data_only=False)
            try:
                rows = None
                for sheet in book:
                    for index, values in enumerate(sheet.iter_rows(max_row=8, values_only=True), 1):
                        headers = [text(v) for v in values]
                        wide = kind == 'cost' and cost_workbooks.is_wide(headers)
                        if not wide and not set(required).issubset(headers):
                            continue
                        if len([h for h in headers if h]) != len(set(h for h in headers if h)):
                            raise ValidationError('表头有重复列，请修正。')
                        rows = []
                        if wide:
                            wide_headers = headers
                        for row_no, values in enumerate(sheet.iter_rows(min_row=index+1, values_only=True), index+1):
                            row = {key:text(value) for key, value in zip(headers, values) if key}
                            if kind == 'cost' and cost_workbooks.OCCURRENCE_COLUMN in headers:
                                value = values[headers.index(cost_workbooks.OCCURRENCE_COLUMN)]
                                if isinstance(value, datetime) and value.time() == datetime.min.time():
                                    row[cost_workbooks.OCCURRENCE_COLUMN] = value.date().isoformat()
                            # 忽略模板末尾仅保留计算公式的空行。
                            inputs = headers if wide else [key for key in required if key not in ['年度薪酬预算','年度合计','社保公积金费率']] if kind == 'annual' else required
                            if not any(row.get(key) for key in inputs):
                                continue
                            row.update(_row=row_no, _sheet=sheet.title)
                            if kind == 'annual':
                                row['_global_rate'] = text(sheet.cell(2, 2).value)
                            rows.append(row)
                            if len(rows) > 5000:
                                raise ValidationError('每批最多5000条记录。')
                        break
                    if rows is not None:
                        break
                if rows is None:
                    raise ValidationError(f'未找到“{TEMPLATES[kind][0]}”对应表头；支持使用说明在首张表的多表工作簿。')
            finally:
                book.close()
        except (BadZipFile, KeyError, OSError, ValueError):
            raise ValidationError('无法读取工作簿，请上传有效的xlsx文件。')
    else:
        raise ValidationError('仅支持.xlsx或UTF-8 CSV。')
    filtered, skipped = [], 0
    for row in rows:
        row.pop('_key', None)
        row.pop('_wide', None)
        row.pop('_summary_only', None)
        label = row.get('组织名称') if kind == 'annual' else row.get('版本号') if kind == 'headcount' else row.get('期间')
        identity = ['岗位名称','职级','编制数'] if kind == 'annual' else ['期间','组织编码','岗位名称','职级'] if kind == 'headcount' else ['组织编码','工号','科目编码','科目名称']
        if label in ['合计','总计'] and not any(row.get(k) for k in identity):
            skipped += 1
        else:
            filtered.append(row)
    rows = filtered
    if wide_headers is not None:
        rows = cost_workbooks.expand_rows(rows, wide_headers)
    if not rows or len(rows) > 5000:
        raise ValidationError('每批请上传1至5000条业务记录（合计行不作为明细）。')
    rows[0]['_skipped_totals'] = skipped
    return rows


def scope_for_row(user, row, kind):
    allowed = organizations(user, salary=kind in ['cost', 'budget', 'annual'])
    if row.get('组织编码'):
        org = allowed.filter(code=row['组织编码']).first()
    elif kind == 'annual':
        matches = list(allowed.filter(name=row.get('组织名称', ''))[:2])
        org = matches[0] if len(matches) == 1 else None
    else:
        raise ValidationError('组织编码不能为空，请核对原文件。')
    if not org:
        raise ValidationError('组织不存在、名称不唯一或未获授权；请先建立组织并使用准确组织编码。')
    if row.get('组织名称') and row['组织名称'] != org.name:
        raise ValidationError('组织编码与组织名称不一致，请核对基础资料。')
    return org


def row_period(row):
    try:
        month = datetime.strptime(row['期间'], '%Y-%m').date()
    except (ValueError, KeyError):
        raise ValidationError('期间请填写YYYY-MM，例如2026-11。')
    period = m.Period.objects.filter(month=month).first()
    if not period:
        raise ValidationError('经营月份尚未建立，请先在基础资料建立该月份。')
    open_period(period)
    return period


def monthly_cost_lines(period, org, employee, item):
    from django.db.models import Q
    query = m.CostLine.objects.filter(period=period, organization=org, employee=employee, expense__isnull=True)
    if item.code == '2-00':
        names = m.CostItem.objects.filter(category__code='2', company_borne=True).values('name')
        return query.filter(Q(cost_item__category__code='2', cost_item__company_borne=True) |
            Q(cost_item__isnull=True, item__in=names))
    return query.filter(Q(cost_item=item) | Q(cost_item__isnull=True, item=item.name))


def cost_summary_errors(user, rows, *, as_of=None):
    errors, seen = [], set()
    for row in rows:
        key = (row.get('_sheet'), row.get('_row'))
        if '补充费用汇入 / 元' not in row or key in seen:
            continue
        seen.add(key)
        try:
            org = scope_for_row(user, row, 'cost')
            month = datetime.strptime(row['期间'], '%Y-%m').date()
        except (ValidationError, ValueError, KeyError):
            continue  # The normal row validation reports invalid identities and scope.
        lines = m.CostLine.objects.filter(organization=org, period__month=month, expense__isnull=False)
        lines = lines.filter(employee__number=row['工号']) if row.get('工号') else lines.filter(employee__isnull=True)
        if as_of:
            lines = lines.filter(batch__created_at__lte=as_of)
        current = lines.aggregate(value=Sum('amount'))['value'] or Decimal('0')
        try:
            supplied = number(row.get('补充费用汇入 / 元') or '0', '补充费用汇总')
            if supplied == current:
                continue
            detail = f'填写 {supplied:.2f} 元，系统汇总 {current:.2f} 元。'
        except ValidationError:
            detail = '汇总列包含无效金额。'
        errors.append(dict(row=row['_row'], sheet=row.get('_sheet', 'CSV'), message=(
            f'{row.get("姓名") or "部门费用"}（{row.get("工号") or org.code}）：补充费用汇入 / 元是自动汇总列，'
            f'{detail}请到“补充费用”按具体科目录入或修改；月度成本表请重新下载后填写。')))
    return errors


def validate_native(user, rows, kind, metadata):
    clean, errors, seen = [], [], set()
    cost_modes = {}
    if kind == 'cost':
        errors = cost_summary_errors(user, rows)
    duplicates, updates, total = 0, 0, Decimal(0)
    for row in rows:
        try:
            org = scope_for_row(user, row, kind)
            period = row_period(row) if kind != 'annual' else None
            if kind == 'cost' and row.get('_summary_only'):
                continue
            if kind == 'annual':
                period = m.Period.objects.filter(pk=metadata.get('period_id')).first()
                if not period:
                    raise ValidationError('请先选择已建立的经营月份，用其年度标记测算参考。')
                open_period(period)
            data = dict(org=org, period=period, row=row)
            status = 'new'
            if kind == 'headcount':
                for field in ['版本号','岗位名称','职级','测算方法','状态']:
                    if not row.get(field):
                        raise ValidationError(f'{field}不能为空。')
                if row['状态'] not in ['生效','审批中','草案','草稿']:
                    raise ValidationError('状态支持生效、审批中、草案；失效操作请单独核查后处理。')
                approved = row['状态'] == '生效'
                if approved and not row.get('备注'):
                    raise ValidationError('生效编制请在备注填写批准依据。')
                count = number(row['编制数'], '编制数', True)
                plan = m.Plan.objects.filter(organization=org, period=period, position=row['岗位名称'], grade=row['职级']).first()
                values = dict(headcount=count, approved=approved, basis=row.get('备注',''), method=row.get('测算方法',''), position_code=row.get('岗位编码',''))
                old = m.PlanVersion.objects.filter(plan=plan, version=row['版本号']).first() if plan else None
                if old:
                    if any(getattr(old, key) != value for key,value in values.items()):
                        raise ValidationError('该编制版本已保存且内容不同，请使用新的版本号。')
                    status = 'duplicate'
                elif plan:
                    status = 'update'
                key = (org.pk, period.pk, row['岗位名称'], row['职级'])
                data.update(plan=plan, values=values, version=row['版本号'])
            elif kind == 'people':
                for field in ['工号','姓名','岗位名称','职级']:
                    if not row.get(field):
                        raise ValidationError(f'{field}不能为空。')
                employee = m.Employee.objects.filter(number=row['工号']).first()
                if employee and employee.name != row['姓名']:
                    raise ValidationError('工号与已有姓名不一致，请先核对员工档案。')
                assignment = m.Assignment.objects.filter(employee=employee, period=period).first() if employee else None
                if assignment and (assignment.organization_id != org.pk or assignment.position != row['岗位名称'] or assignment.grade != row['职级']):
                    raise ValidationError('已有月度归属不可移动，请核对月份、组织、岗位和职级。')
                values = dict(at_start=boolean(row['月初在册'],'月初在册'), at_end=boolean(row['月末在册'],'月末在册'), in_headcount=boolean(row['是否计入编制'],'是否计入编制'))
                days = [number(row[k], k) if row.get(k) else None for k in ['在岗工作日','应出勤工作日']]
                if (days[0] is None) != (days[1] is None) or (days[0] is not None and not (0 <= days[0] <= days[1] <= 31 and days[1] > 0)):
                    raise ValidationError('出勤天数须成对填写，满足0≤在岗≤应出勤≤31；也可同时留空。')
                values.update(on_duty_days=days[0], required_days=days[1])
                status = 'duplicate' if assignment and all(getattr(assignment,k)==v for k,v in values.items()) else 'update' if assignment else 'new'
                key = (period.pk,row['工号'])
                data.update(employee=employee, assignment=assignment, values=values)
            elif kind == 'cost':
                item = m.CostItem.objects.select_related('category').filter(code=row.get('科目编码')).first()
                if not item or item.name != row.get('科目名称') or (not item.company_borne and item.code not in ['2-P', '3-P']):
                    raise ValidationError('科目编码/名称不匹配，请对照成本科目字典。')
                if item.company_borne and item.category.code == '2' and item.code != '2-00':
                    raise ValidationError('企业社保分项请合并为单位社保（2-00）总额填写，避免与总额重复计费。历史分项仍可查看。')
                employee = m.Employee.objects.filter(number=row['工号']).first() if row.get('工号') else None
                shared = boolean(row.get('是否分摊'),'是否分摊')
                if not shared or row.get('工号'):
                    if not employee or not employee_in_organization(employee, org, period):
                        raise ValidationError('员工不存在或没有该月组织归属，请先关联业务组花名册中的员工档案或导入人员月度快照。')
                    if employee.name != row.get('姓名'):
                        raise ValidationError('工号与姓名不一致。')
                if shared == item.category.direct:
                    raise ValidationError('是否分摊须与科目分类一致：第10类填是，第1—9类填否。')
                amount = number(row.get('金额'),'金额')
                if not item.company_borne and amount < 0:
                    raise ValidationError('个人缴纳金额不能小于0。')
                if not row.get('数据来源') or not row.get('批次号'):
                    raise ValidationError('数据来源和批次号不能为空。')
                occurred_on = None
                key = (period.pk, org.pk, employee.pk if employee else None, item.pk)
                raw_date = text(row.get(cost_workbooks.OCCURRENCE_COLUMN))
                if raw_date:
                    try:
                        occurred_on = date.fromisoformat(raw_date)
                        if occurred_on.isoformat() != raw_date:
                            raise ValueError
                    except ValueError:
                        raise ValidationError('发生日期请填写 YYYY-MM-DD。')
                    if occurred_on.replace(day=1) != period.month:
                        raise ValidationError('发生日期必须在归属月份内。')
                    if not item.company_borne:
                        raise ValidationError('个人缴纳金额按月核对，发生日期请留空。')
                if item.company_borne:
                    lines = monthly_cost_lines(period, org, employee, item)
                    by_date = occurred_on is not None
                    if (key in cost_modes and cost_modes[key] != by_date
                            or lines.filter(occurred_on__isnull=by_date).exists()):
                        raise ValidationError('同一工号和科目已有月度余额或按日余额，请沿用原归档口径，避免重复计费。')
                    cost_modes[key] = by_date
                    posted = lines.filter(occurred_on=occurred_on).aggregate(value=Sum('amount'))['value']
                else:
                    posted = m.PersonalContribution.objects.filter(period=period, organization=org, employee=employee,
                        cost_item=item).values_list('amount', flat=True).first()
                current = posted if posted is not None else Decimal(0)
                if (amount < 0 or shared) and not row.get('备注') and (not row.get('_wide') or amount != current):
                    raise ValidationError('负数或分摊费用请在备注填写依据。')
                if amount - current < 0 and not row.get('备注'):
                    raise ValidationError('本次调减形成负向更正差额，请在备注填写更正依据。')
                status = 'duplicate' if posted is not None and current == amount else 'update' if posted is not None else 'new'
                key += (occurred_on,)
                data.update(item=item,employee=employee,amount=amount,current=current,delta=amount-current,occurred_on=occurred_on)
                if item.company_borne:
                    total += amount
            elif kind == 'budget':
                if row.get('状态') != '生效':
                    raise ValidationError('此入口仅接受明确生效的批准月度预算；测算请选年度参考。')
                plan = m.Plan.objects.filter(organization=org, period=period, position=row.get('岗位名称'), grade=row.get('职级'), approved=True).first()
                if not plan or plan.version != row.get('编制版本'):
                    raise ValidationError('请先批准对应岗位编制，并填写当前生效编制版本。')
                if not row.get('预算版本') or not row.get('备注'):
                    raise ValidationError('预算版本和备注中的批准依据不能为空。')
                amount = number(row.get('批准月度预算'),'批准月度预算')
                if amount < 0:
                    raise ValidationError('批准预算不能为负数。')
                budget = m.Budget.objects.filter(plan=plan).first()
                old = m.BudgetVersion.objects.filter(budget=budget,version=row['预算版本']).first() if budget else None
                if old:
                    if old.amount != amount or old.headcount_version != plan.version or old.basis != row['备注']:
                        raise ValidationError('该预算版本已保存且内容不同，请使用新版本号。')
                    status = 'duplicate'
                elif budget:
                    status = 'update'
                key = (period.pk,org.pk,plan.pk)
                data.update(plan=plan,budget=budget,amount=amount)
                total += amount
            else:
                rate_value = row['社保公积金费率']
                if rate_value in ['=$B$2','=B2','=IF($B$2="","",$B$2)']:
                    rate_value = row.get('_global_rate','')
                try:
                    rate = Decimal(rate_value)
                    if not rate.is_finite() or not 0 <= rate <= 1:
                        raise InvalidOperation
                except InvalidOperation:
                    raise ValidationError('社保公积金费率请填写0至1之间的数值。')
                count = number(row['编制数'],'编制数',True)
                number(row['现有在编'],'现有在编',True)
                salary = number(row['月薪酬标准'],'月薪酬标准')
                welfare = number(row['福利预算'],'福利预算')
                hiring = number(row['招聘预算'],'招聘预算')
                if min(salary,welfare,hiring) < 0:
                    raise ValidationError('年度测算参数不能为负。')
                annual_salary = (count * salary * (1 + rate) * 12).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
                amount = annual_salary + welfare + hiring
                number(str(amount),'年度测算合计')
                for field, calculated in [('年度薪酬预算',annual_salary),('年度合计',amount)]:
                    if row.get(field) and not row[field].startswith('=') and number(row[field],field) != calculated:
                        raise ValidationError(f'{field}与编制×月薪×(1+费率)×12的测算结果不一致。')
                version = metadata.get('version','V1.0')
                estimate = m.AnnualEstimate.objects.filter(organization=org,year=period.month.year,position=row['岗位名称'],grade=row['职级'],version=version).first()
                assumptions = {k:row[k] for k in ['编制数','现有在编','月薪酬标准','福利预算','招聘预算']}
                assumptions['社保公积金费率'] = str(rate)
                if estimate:
                    if estimate.amount != amount or estimate.assumptions != assumptions:
                        raise ValidationError('该年度参考版本已存在且内容不同，请在上传时填写新参考版本。')
                    status = 'duplicate'
                key = (org.pk,period.month.year,row['岗位名称'],row['职级'])
                data.update(amount=amount,assumptions=assumptions,version=version)
                total += amount
            if key in seen:
                raise ValidationError('文件内同一业务键重复，请先合并为一条记录。')
            seen.add(key)
            # 限制所有保存到模型的文本，避免预览通过后数据库才拒绝。
            limits = {'岗位名称':80,'职级':30,'工号':40,'姓名':80,'版本号':50,'预算版本':50,'岗位编码':40,'测算方法':80,'批次号':100,'数据来源':80,'备注':300}
            if any(len(row.get(k,'')) > limit for k,limit in limits.items()):
                raise ValidationError('字段过长：岗位/姓名最多80字、职级30字、版本50字、备注300字。')
            data['status'] = status
            duplicates += status == 'duplicate'
            updates += status == 'update'
            clean.append(data)
        except ValidationError as exc:
            message = '；'.join(exc.messages)
            if row.get('_wide'):
                message = f'{row["科目名称"]}：{message}'
            errors.append(dict(row=row['_row'],sheet=row['_sheet'],message=message))
    return clean, errors, duplicates, updates, total


def batch_errors(user, batch):
    errors = list(batch.errors)
    if batch.kind == 'cost' and not batch.committed:
        errors.extend(error for error in cost_summary_errors(user, batch.rows) if error not in errors)
    return errors


def fingerprint(data, kind):
    if kind == 'cost':
        return str(data['current'])
    if kind == 'headcount':
        obj = data['plan']
        return [obj.version,obj.headcount,obj.approved] if obj else None
    if kind == 'budget':
        obj = data['budget']
        return [data['plan'].version,obj.version,str(obj.amount)] if obj else [data['plan'].version]
    if kind == 'people':
        obj = data['assignment']
        return [obj.pk, str(obj.at_start),str(obj.at_end),str(obj.in_headcount),str(obj.on_duty_days),str(obj.required_days)] if obj else None
    return data['status']


def preview_workbook(user, upload, kind, period, version='V1.0'):
    rows = read_upload(upload,kind)
    metadata = dict(period_id=period.pk if period else None, version=version.strip(), year=period.month.year if period else None)
    if not metadata['version'] or len(metadata['version']) > 50:
        raise ValidationError('参考版本请填写1至50字。')
    clean, errors, duplicates, updates, total = validate_native(user,rows,kind,metadata)
    metadata.update(skipped_totals=rows[0].get('_skipped_totals',0),duplicates=duplicates,updates=updates,total=str(total),valid=len(clean),
                    baseline={cost_workbooks.row_key(d['row']):fingerprint(d,kind) for d in clean},
                    decisions={cost_workbooks.row_key(d['row']):dict(status=d['status'], before=str(d['current']) if kind == 'cost' else '',delta=str(d['delta']) if kind == 'cost' else '') for d in clean})
    authorized_ids = set()
    for row in rows:
        try:
            authorized_ids.add(scope_for_row(user,row,kind).pk)
        except ValidationError:
            continue
    metadata['authorized_org_ids'] = sorted(authorized_ids)
    batch = m.ImportBatch.objects.create(owner=user,kind=kind,filename=upload.name[:200],rows=rows,errors=errors,metadata=metadata)
    return dict(batch_id=batch.pk,errors=errors,duplicates=duplicates,updates=updates,total=total,valid=len(clean))


def check_batch_scope(user, batch):
    if batch.kind not in TEMPLATES:
        raise ValidationError('请通过对应模块的Excel导入入口查看和确认该批次。')
    allowed = set(organizations(user, salary=batch.kind in ['cost','budget','annual']).values_list('pk',flat=True))
    if (batch.kind in ['cost','budget','annual'] and not allowed) or not set(batch.metadata.get('authorized_org_ids',[])).issubset(allowed):
        raise PermissionDenied('原预览中的组织授权已变化，不能查看或提交该批次。')


def commit_native(user, batch):
    check_batch_scope(user,batch)
    if batch.committed:
        return 0
    if batch.kind == 'annual':
        raise ValidationError('旧年度参考已停用，请通过编制与年度预算导入；历史记录保留只读。')
    if batch.errors:
        raise ValidationError('本批次存在错误，请修正后重新上传；整批未写入。')
    # 所有业务操作以月份锁串行，组织锁同时保护跨月共享的员工工号。
    org_ids = sorted({scope_for_row(user,row,batch.kind).pk for row in batch.rows})
    list(m.Organization.objects.select_for_update().filter(pk__in=org_ids).order_by('pk'))
    period_ids = {row_period(row).pk for row in batch.rows} if batch.kind != 'annual' else {batch.metadata['period_id']}
    list(m.Period.objects.select_for_update().filter(pk__in=period_ids).order_by('pk'))
    clean,errors,_,_,_ = validate_native(user,batch.rows,batch.kind,batch.metadata)
    if errors:
        raise ValidationError('提交校验失败，请重新预览：'+'；'.join(e['message'] for e in errors[:3]))
    for data in clean:
        if fingerprint(data,batch.kind) != batch.metadata['baseline'].get(cost_workbooks.row_key(data['row'])):
            raise ValidationError('预览后数据已变化，请重新预览再提交；本批次未写入。')
    written = 0
    for data in clean:
        if data['status'] == 'duplicate':
            continue
        row, org, period = data['row'],data['org'],data['period']
        if batch.kind == 'headcount':
            plan = data['plan']
            if not plan:
                plan = m.Plan.objects.create(organization=org,period=period,position=row['岗位名称'],grade=row['职级'],headcount=0,approved=False,version='',basis='')
            m.PlanVersion.objects.create(plan=plan,version=data['version'],**data['values'])
            if data['values']['approved']:
                plan.headcount,plan.approved,plan.version,plan.basis = data['values']['headcount'],True,data['version'],data['values']['basis']
                plan.save()
        elif batch.kind == 'people':
            employee = data['employee'] or m.Employee.objects.create(number=row['工号'],name=row['姓名'])
            m.Assignment.objects.update_or_create(employee=employee,period=period,defaults=dict(organization=org,position=row['岗位名称'],grade=row['职级'],**data['values']))
        elif batch.kind == 'cost':
            if data['item'].company_borne:
                m.CostLine.objects.create(period=period,organization=org,employee=data['employee'],item=data['item'].name,cost_item=data['item'],
                    amount=data['delta'],reported_amount=data['amount'],occurred_on=data['occurred_on'],
                    kind='direct' if data['item'].category.direct else 'shared',
                    source_system='中文表单',source_id=f'{batch.pk}:{cost_workbooks.row_key(row)}',source_document=row['批次号'],source_kind=row['数据来源'],
                    note=row.get('备注',''),batch=batch,source_row=row['_row'])
            else:
                m.PersonalContribution.objects.update_or_create(period=period, organization=org, employee=data['employee'],
                    cost_item=data['item'], defaults=dict(amount=data['amount'], batch=batch, note=row.get('备注', '')))
        elif batch.kind == 'budget':
            budget,_ = m.Budget.objects.update_or_create(plan=data['plan'],defaults=dict(amount=data['amount'],version=row['预算版本'],headcount_version=data['plan'].version))
            m.BudgetVersion.objects.create(budget=budget,version=row['预算版本'],amount=data['amount'],headcount_version=data['plan'].version,basis=row['备注'])
        written += 1
    batch.committed = True
    batch.save(update_fields=['committed'])
    m.Audit.objects.create(user=user,action='中文表单导入',detail=dict(batch=batch.pk,kind=batch.kind,written=written,updates=batch.metadata['updates']))
    return written
