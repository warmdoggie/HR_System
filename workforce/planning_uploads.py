"""Excel inputs for the current goal, staffing and personnel budget screens."""
import csv
import io
import json
import re
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from . import models as m
from .revenue import can_edit_team, goal_department_groups, record_revision, save_values, snapshot
from .staffing_approvals import StaffingApprovalForm, approval_version, approvals_for, save_approval
from .staffing_measurement import StaffingMeasurementForm, measure_staffing
from .staffing_people import department_directory

LABELS = {'personnel_budget': '人员预算', 'revenue_goals': '经营目标',
          'staffing_inputs': '编制测算参数', 'staffing_approved': '核定编制', 'staffing_budget': '编制与预算'}
HEADERS = {
    'personnel_budget': ['业务组编号', '组织名称', '岗位名称', '职级', '编制数', '现有在编',
                         '在编月实际薪酬合计', '新增编制', '职级薪酬中位值', '社保公积金费率',
                         '年度薪酬预算', '福利预算', '招聘预算', '年度合计'],
    'revenue_goals': ['团队', '部门/事业部', '业务组/目标单元', '填报层级',
                      '开始日期', '结束日期', '营收目标', '人均营收目标', '目标单元编号'],
    'staffing_inputs': ['业务组编号', '组织名称', '测算方法', '业务人数', '支撑比例（%）',
                        '总标准工时', '单人可用工时', '出勤率（%）', '依据'],
    'staffing_approved': ['业务组编号', '组织名称', '核定编制数', '依据'],
}
GOAL_IDENTITY_HEADERS = ['团队', '部门/事业部', '业务组/目标单元', '填报层级', '目标单元编号']


def text(value):
    if isinstance(value, (date, datetime)):
        return value.strftime('%Y-%m-%d')
    return str(value).strip() if value is not None else ''


def departments(user, period):
    ids = [row['id'] for row in department_directory(user, period)]
    return {str(row.pk): row for row in m.StaffingDepartment.objects.filter(pk__in=ids).select_related('team')}


def units(user):
    return {str(row.pk): row for row in m.RevenueUnit.objects.select_related('parent')
            if (row.is_team and can_edit_team(user, row)) or
            (not row.is_team and (can_edit_team(user, row.parent) if row.parent_id else user.is_superuser))}


def goal_paths(directory):
    groups = goal_department_groups(directory.values())
    return {key: {'团队': unit.name if unit.is_team else unit.parent.name if unit.parent_id else '待归属团队',
                  '部门/事业部': '—' if unit.is_team else groups.get(unit.pk) or '未分类部门',
                  '业务组/目标单元': unit.name,
                  '填报层级': '团队总目标' if unit.is_team else '部门/业务组目标'}
            for key, unit in directory.items()}


def workbook_bytes(user, kind, period):
    if kind == 'staffing_budget':
        from .planning_bundle import workbook_bytes as bundle_workbook
        return bundle_workbook(user, period)
    book = Workbook()
    guide = book.active
    guide.title = '说明'
    guide.append([LABELS[kind] + '标准导入模板'])
    guide.append(['归档月份', str(period)])
    guide.append(['编号、名称请保留；可增加行或删除不需修改的行；空白业务行请删除。'])
    guide.append(['先上传校验并核对预览，再确认保存。测算参数不会自动变成核定编制。'])
    if kind == 'revenue_goals':
        guide.append(['每个团队一个工作表；团队、部门/事业部、业务组/目标单元及编号已预填，请保留组织归属。'])
        guide.append(['填写开始日期、结束日期、营收目标（元）、人均营收目标（元/人）；团队总目标不填写人均营收。'])
        guide.append(['团队总目标与下属目标分别保存，不相加；部门/事业部列用于标明归属，不新增汇总目标。'])
        guide.append(['各团队表均会导入；保留未改的当前值，或删除不需修改的行/工作表；空白金额表示清空目标。'])
        guide.append(['新增部门或小组：新增一行，编号留空，填写已有授权团队、部门/事业部、业务组/目标单元。填报层级可留空。'])
        guide.append(['新部门请填写新的部门/事业部名称及其首个目标单元；预览会标出新增，确认后系统创建并生成编号。'])
        guide.append(['同一团队、部门及名称已存在时识别为更新；已有编号保持原归属，不用于重命名或调动。新增团队需先维护团队目录。'])
    else:
        guide.append(['金额单位：元；比例法及出勤率用百分数，例如10表示10%。'])
        guide.append(['预算年度', period.month.year, '预算企业费率用小数，例如0.285；年度预算按12个月计算，结果列由系统重算。'])
        guide.append(['同一业务组、岗位、职级一行：在编人员填月实际薪酬合计，新增名额用职级薪酬中位值。新增编制由系统按编制数减现有在编计算。'])
        guide.append(['年度薪酬＝（在编月实际薪酬合计＋新增编制×职级薪酬中位值）×（1＋企业费率）×12；实际薪酬请据薪酬台账汇总填报，不能用职级标准替代。'])
        sheet = book.create_sheet('数据')
        sheet.append(HEADERS[kind])
    directory = departments(user, period)
    if kind == 'revenue_goals':
        directory = units(user)
        paths = goal_paths(directory)
        goals = {row.unit_id: row for row in m.RevenueGoal.objects.filter(period=period)}
        sheets = {}
        ordered = sorted(directory.values(), key=lambda unit: (
            not unit.is_team and not unit.parent_id, unit.pk if unit.is_team else unit.parent_id or 0,
            not unit.is_team, paths[str(unit.pk)]['部门/事业部'], unit.pk))
        for unit in ordered:
            team_id = unit.pk if unit.is_team else unit.parent_id
            path = paths[str(unit.pk)]
            if team_id not in sheets:
                title = re.sub(r'[\\/*?:\[\]]', '_', f'{team_id or 0} {path["团队"]}')[:31]
                sheets[team_id] = book.create_sheet(title)
                sheets[team_id].append(HEADERS[kind])
            sheet = sheets[team_id]
            goal = goals.get(unit.pk)
            dates = (goal or goals.get(unit.parent_id) or m.RevenueGoal(period=period)).effective_dates
            row = {'目标单元编号': str(unit.pk), **path, '开始日期': dates[0].isoformat(), '结束日期': dates[1].isoformat(),
                   '营收目标': goal.value if goal else None, '人均营收目标': goal.per_capita_value if goal else None}
            sheet.append([row[key] for key in HEADERS[kind]])
        for sheet in sheets.values():
            sheet.freeze_panes = 'E2'
            sheet.auto_filter.ref = sheet.dimensions
            for row in sheet.iter_rows(min_row=2):
                for cell in row:
                    editable = 5 <= cell.column <= 8
                    cell.fill = PatternFill('solid', fgColor='EEF5FF' if editable else 'F1F4F8')
                    if editable:
                        cell.font = Font(color='2357A3')
                    if cell.column in [7, 8]:
                        cell.number_format = '#,##0.00'
    else:
        approvals = approvals_for(directory.values(), period)
        measurements = {row.department_id: row for row in m.StaffingMeasurement.objects.filter(period=period)}
        budgets = {row.department_id: row for row in saved_budgets(user, period.month.year, period=period)}
        for key, department in directory.items():
            if kind == 'personnel_budget':
                rows = budgets[department.pk].rows if department.pk in budgets else [
                    {'业务组编号': key, '组织名称': department.name,
                     '编制数': approvals[department.pk].headcount if department.pk in approvals else '',
                     '社保公积金费率': '0.285', '福利预算': 0, '招聘预算': 0}]
                for row in rows:
                    sheet.append([row.get(header, '') for header in HEADERS[kind]])
            elif kind == 'staffing_approved':
                approval = approvals.get(department.pk)
                sheet.append([key, department.name, approval.headcount if approval else None,
                              approval.basis if approval else ''])
            elif not department.revenue_unit_id:
                saved = measurements.get(department.pk)
                inputs = saved.inputs if saved else {}
                method = saved.method if saved else department.method
                sheet.append([key, department.name, {'ratio': '比例法', 'hours': '工时法'}.get(method, ''),
                              *(inputs.get(field, '') for field in ['business_people', 'support_ratio',
                                'work_hours', 'person_hours', 'attendance']), saved.basis if saved else ''])
    catalog = book.create_sheet('目录')
    if kind == 'revenue_goals':
        catalog.append(GOAL_IDENTITY_HEADERS)
        for unit in ordered:
            row = {'目标单元编号': str(unit.pk), **paths[str(unit.pk)]}
            catalog.append([row[key] for key in GOAL_IDENTITY_HEADERS])
    else:
        catalog.append(['业务组编号', '组织名称', '上级部门', '团队'])
        for row in department_directory(user, period):
            catalog.append([str(row['id']), row['name'], row['group'], row['team']])
    for tab in book:
        if not tab.freeze_panes:
            tab.freeze_panes = 'A2'
        for cell in tab[1]:
            cell.font = Font(color='FFFFFF', bold=True)
            cell.fill = PatternFill('solid', fgColor='36598D')
        for column in tab.columns:
            tab.column_dimensions[column[0].column_letter].width = 23
            for cell in column:
                if cell.data_type == 'f' or isinstance(cell.value, str) and cell.value.startswith(('=', '+', '-', '@')):
                    cell.data_type = 's'
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def read_rows(upload, kind, *, sheet_name=None):
    if upload.size > 5 * 1024 * 1024:
        raise ValidationError('文件不能超过5MB。')
    required = set(HEADERS[kind])
    if kind == 'revenue_goals':
        required -= {'团队', '部门/事业部', '填报层级'}
    if kind == 'personnel_budget':
        required -= {'业务组编号', '新增编制', '年度薪酬预算', '年度合计'}
    rows = []

    def append(values, headers, line, rate='', sheet='CSV'):
        row = {key: text(value) for key, value in zip(headers, values) if key}
        identity = '业务组/目标单元' if kind == 'revenue_goals' else '组织名称'
        if not any(row.values()) or (row.get(identity) in ['合计', '总计'] and
                                     not row.get('岗位名称') and not row.get('业务组编号')):
            return
        row.update(_row=line, _global_rate=rate, _sheet=sheet)
        rows.append(row)
        if len(rows) > 5000:
            raise ValidationError('每批最多5000条明细。')

    if upload.name.lower().endswith('.csv'):
        if sheet_name:
            raise ValidationError('编制与预算请上传完整的XLSX工作簿。')
        try:
            reader = csv.reader(io.StringIO(upload.read().decode('utf-8-sig')))
            headers = [text(value) for value in next(reader, [])]
            if kind == 'revenue_goals':
                headers = ['业务组/目标单元' if header == '名称' else header for header in headers]
            if len(headers) > 100 or not required.issubset(headers) or len(set(headers)) != len(headers):
                raise ValidationError('表头不完整或重复，请使用本页模板。')
            for line, values in enumerate(reader, 2):
                if len(values) != len(headers):
                    raise ValidationError(f'第{line}行列数与表头不一致。')
                append(values, headers, line)
        except (UnicodeDecodeError, csv.Error):
            raise ValidationError('无法读取CSV，请使用UTF-8编码并检查单元格长度。')
    elif upload.name.lower().endswith('.xlsx'):
        try:
            with ZipFile(upload) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > 30 * 1024 * 1024:
                    raise ValidationError('工作簿解压后过大，请拆分上传。')
            upload.seek(0)
            book = load_workbook(upload, read_only=True, data_only=False)
            try:
                if sheet_name and sheet_name not in book.sheetnames:
                    raise ValidationError(f'缺少“{sheet_name}”工作表，请使用编制与预算模板；不需更新的sheet保留表头即可。')
                if sheet_name:
                    from .planning_bundle import SHEETS
                    unknown = set(book.sheetnames) - {'说明', '目录', *SHEETS.values()}
                    if unknown:
                        raise ValidationError('不识别工作表：' + '、'.join(sorted(unknown)) + '。请保留编制与预算模板中的标准sheet名称。')
                found = False
                for sheet in [book[sheet_name]] if sheet_name else book:
                    for line, values in enumerate(sheet.iter_rows(max_row=8, max_col=101, values_only=True), 1):
                        headers = [text(value) for value in values]
                        if sheet_name:
                            headers = ['组织名称' if header == '业务组' else header for header in headers]
                        if kind == 'revenue_goals':
                            headers = ['业务组/目标单元' if header == '名称' else header for header in headers]
                        while headers and not headers[-1]:
                            headers.pop()
                        if not required.issubset(headers):
                            goal_header = '目标单元编号' in headers or ('业务组/目标单元' in headers and
                                any(label in headers for label in ['营收目标', '人均营收目标', '开始日期', '结束日期']))
                            is_catalog = sheet.title == '目录' and set(headers) == set(GOAL_IDENTITY_HEADERS)
                            if kind == 'revenue_goals' and goal_header and not is_catalog:
                                raise ValidationError(f'{sheet.title}：目标表头不完整，请保留标准模板的列名；本工作簿未导入。')
                            continue
                        if len(headers) > 100 or len([h for h in headers if h]) != len(set(h for h in headers if h)):
                            raise ValidationError('表头列数过多或有重复列。')
                        found = True
                        for row_no, values in enumerate(sheet.iter_rows(min_row=line + 1,
                                max_row=min(sheet.max_row or 5009, line + 5002),
                                max_col=len(headers), values_only=True), line + 1):
                            append(values, headers, row_no, text(sheet.cell(2, 2).value), sheet.title)
                        if sheet.max_row and sheet.max_row > line + 5002:
                            raise ValidationError('工作表超过5000行，请删除多余空行或拆分上传。')
                        break
                    if found and kind != 'revenue_goals':
                        break
                if not found:
                    raise ValidationError(f'{sheet_name or "工作簿"}：未找到标准表头，请使用本页模板。')
            finally:
                book.close()
        except (BadZipFile, ParseError, KeyError, OSError, ValueError):
            raise ValidationError('无法读取文件，请使用有效的XLSX工作簿。')
    else:
        raise ValidationError('仅支持XLSX或UTF-8 CSV。')
    if not rows and not sheet_name:
        raise ValidationError('没有可导入的明细。')
    return rows


def money(value, label, *, optional=False):
    field = forms.DecimalField(label=label, max_digits=16, decimal_places=2, min_value=0, required=not optional)
    try:
        return field.clean(value)
    except ValidationError as exc:
        raise ValidationError(f'{label}：' + '；'.join(exc.messages))


def calculate_personnel_budget(row):
    for label in ['编制数', '现有在编']:
        try:
            row[label] = str(forms.IntegerField(min_value=0, max_value=100000).clean(row.get(label)))
        except ValidationError as exc:
            raise ValidationError(f'{label}：' + '；'.join(exc.messages))
    existing = int(row['现有在编'])
    additional = int(row['编制数']) - existing
    if additional < 0:
        raise ValidationError('现有在编超过预算编制数，请先核对编制，不能用负数新增名额抵减在编费用。')
    actual = money(row.get('在编月实际薪酬合计'), '在编月实际薪酬合计', optional=existing == 0)
    median = money(row.get('职级薪酬中位值'), '职级薪酬中位值', optional=additional == 0)
    if not existing and actual:
        raise ValidationError('现有在编为0时，在编月实际薪酬合计须为0或留空。')
    for label in ['福利预算', '招聘预算']:
        row[label] = str(money(row.get(label), label))
    rate = row.get('社保公积金费率', '')
    if rate in ['=$B$2', '=B2', '=IF($B$2="","",$B$2)']:
        rate = row.get('_global_rate')
    rate = forms.DecimalField(min_value=0, max_value=1, max_digits=5, decimal_places=4).clean(rate)
    existing_base = ((actual or Decimal(0)) * 12).quantize(Decimal('.01'))
    new_base = (additional * (median or Decimal(0)) * 12).quantize(Decimal('.01'))
    base = existing_base + new_base
    salary = (base * (1 + rate)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    total = salary + Decimal(row['福利预算']) + Decimal(row['招聘预算'])
    money(str(total), '年度合计')
    row.update(新增编制=str(additional), 在编月实际薪酬合计=str(actual) if actual is not None else '',
        职级薪酬中位值=str(median) if median is not None else '', 社保公积金费率=str(rate),
        年度薪酬预算=str(salary), 年度合计=str(total), _base=str(base),
        _existing_base=str(existing_base), _new_base=str(new_base))
    return row


def resolve_goal(row, directory, paths):
    code = row.get('目标单元编号', '')
    name = row.get('业务组/目标单元', row.get('名称', ''))
    if code:
        entry = directory.get(code)
        if not entry or entry.name != name:
            raise ValidationError('编号与名称不一致或未获授权；已有行请保留编号，新增行编号留空。')
    elif row.get('团队'):
        teams = [entry for entry in directory.values() if entry.is_team and entry.name == row['团队']]
        if len(teams) != 1:
            raise ValidationError('所属团队不存在或未获授权；只能在已有授权团队内新增。')
        team = teams[0]
        if row.get('填报层级') == '团队总目标':
            entry = team
            if name != team.name:
                raise ValidationError('团队总目标的名称必须与团队名称一致。')
        else:
            group = row.get('部门/事业部', '')
            if not name or len(name) > 80 or not group or len(group) > 80 or group in ['—', '未分类部门']:
                raise ValidationError('编号留空时，请填写部门/事业部及业务组/目标单元，名称最多80字。')
            matches = [entry for entry in directory.values() if entry.parent_id == team.pk and entry.name == name]
            entry = matches[0] if matches else None
            if not entry:
                if row.get('填报层级') not in ['', None, '部门/业务组目标']:
                    raise ValidationError('新增小组的填报层级请留空或填写“部门/业务组目标”。')
                if m.StaffingDepartment.objects.filter(team=team, name=name).exists():
                    raise ValidationError('同团队编制目录已有该名称，请先核对目录；不会自动转换已有小组的测算方法。')
                existing_group = m.StaffingDepartment.objects.filter(team=team, group=group).exists()
                row.update(_id=None, _team_id=team.pk,
                    _decision='新增目标单元' if existing_group else '新增部门及目标单元')
                row.update({'目标单元编号': '', '业务组/目标单元': name, '填报层级': '部门/业务组目标'})
                return None
    else:
        matches = [entry for entry in directory.values() if entry.name == name]
        if len(matches) != 1:
            raise ValidationError('新增行请填写团队、部门及目标单元；已有同名目标请保留系统编号。')
        entry = matches[0]
    path = paths[str(entry.pk)]
    for label, value in path.items():
        if label == '填报层级' and not row.get(label):
            continue
        if label in row and row[label] != value:
            raise ValidationError(f'{label}与系统归属不一致，请保留已有组织的归属信息。')
    row.update(path)
    row.update(_id=entry.pk, _team_id=entry.pk if entry.is_team else entry.parent_id,
               _decision='更新目标', 目标单元编号=str(entry.pk))
    return entry


def validate(user, rows, kind, period, version):
    if period.closed:
        raise ValidationError('该月份已关账，不能导入。')
    if not version or len(version) > 50:
        raise ValidationError('版本号必填，最多50字。')
    directory = units(user) if kind == 'revenue_goals' else departments(user, period)
    paths = goal_paths(directory) if kind == 'revenue_goals' else {}
    department_paths = {str(row['id']): row for row in department_directory(user, period)} if kind != 'revenue_goals' else {}
    clean, errors, seen = [], [], set()
    for raw in rows:
        try:
            row = dict(raw)
            code = row.get('目标单元编号' if kind == 'revenue_goals' else '业务组编号', '')
            name = row.get('业务组/目标单元', row.get('名称', '')) if kind == 'revenue_goals' else row.get('组织名称', '')
            if kind == 'revenue_goals':
                entry = resolve_goal(row, directory, paths)
            else:
                matches = [entry for entry in directory.values() if entry.name == name]
                if not code and row.get('团队'):
                    matches = [entry for entry in matches if department_paths[str(entry.pk)]['team'] == row['团队']
                        and department_paths[str(entry.pk)]['group'] == row.get('部门/事业部')]
                entry = directory.get(code) if code else matches[0] if len(matches) == 1 else None
                if not entry or entry.name != name:
                    raise ValidationError('编号与名称不一致、名称不唯一或未获授权，请使用模板目录。')
                path = department_paths[str(entry.pk)]
                for label, value in [('团队', path['team']), ('部门/事业部', path['group'])]:
                    if label in row and row[label] != value:
                        raise ValidationError(f'{label}与业务组归属不一致，请保留模板中的组织信息。')
                row['_id'] = entry.pk
            if kind == 'personnel_budget':
                row['业务组编号'] = str(entry.pk)
                for label, maximum in [('岗位名称', 80), ('职级', 30)]:
                    if not row.get(label) or len(row[label]) > maximum:
                        raise ValidationError(f'{label}必填，最多{maximum}字。')
                key = (entry.pk, row['岗位名称'], row['职级'])
                calculate_personnel_budget(row)
                row['预算版本'] = version
                if m.PersonnelBudgetVersion.objects.filter(department=entry, year=period.month.year, version=version).exists():
                    raise ValidationError('该业务组此版本已保存，请使用新版本号。')
            elif kind == 'revenue_goals':
                key = entry.pk if entry else ('new', row['_team_id'], name)
                for label in ['营收目标', '人均营收目标']:
                    value = money(row.get(label), label, optional=True)
                    row[label] = str(value) if value is not None else ''
                start, end = [forms.DateField().clean(row.get(label)) for label in ['开始日期', '结束日期']]
                if start > end:
                    raise ValidationError('结束日期不能早于开始日期。')
                row.update(开始日期=start.isoformat(), 结束日期=end.isoformat())
                if entry and entry.is_team and row['人均营收目标']:
                    raise ValidationError('团队汇总不填写人均营收目标，请在下属目标单元填写。')
            else:
                key = entry.pk
                saved = (m.StaffingMeasurement if kind == 'staffing_inputs' else m.StaffingApproval).objects.filter(department=entry, period=period).first()
                if kind == 'staffing_approved':
                    saved = approvals_for([entry], period).get(entry.pk)
                values = {'department': entry.pk, 'period': period.pk, 'basis': row.get('依据'),
                          'version': approval_version(saved, period) if kind == 'staffing_approved'
                              else saved.updated_at.isoformat() if saved else ''}
                if kind == 'staffing_approved':
                    values['headcount'] = row.get('核定编制数')
                    form = StaffingApprovalForm(values)
                else:
                    if entry.revenue_unit_id:
                        raise ValidationError('目标倒推组请上传经营目标，不单独导入测算参数。')
                    values.update(action='save', method={'比例法': 'ratio', '工时法': 'hours'}.get(row.get('测算方法')))
                    for label, field in [('业务人数', 'business_people'), ('支撑比例（%）', 'support_ratio'),
                                         ('总标准工时', 'work_hours'), ('单人可用工时', 'person_hours'), ('出勤率（%）', 'attendance')]:
                        values[field] = row.get(label)
                    form = StaffingMeasurementForm(values)
                if not form.is_valid():
                    raise ValidationError('；'.join(f'{name}：{", ".join(errors)}' for name, errors in form.errors.items()))
                row['_values'] = values
            if key in seen:
                raise ValidationError('同一业务单元重复；预算按业务组、岗位和职级唯一。')
            seen.add(key)
            clean.append(row)
        except ValidationError as exc:
            errors.append(f'{raw.get("_sheet", "CSV")} · 第{raw.get("_row", "?")}行：' + '；'.join(exc.messages))
    if kind == 'revenue_goals':
        by_id = {row['_id']: row for row in clean if row['_id'] is not None}
        for row in clean:
            unit = directory.get(str(row['_id']))
            team_id = unit.parent_id if unit else row['_team_id']
            if team_id:
                parent = by_id.get(team_id)
                goal = m.RevenueGoal.objects.filter(unit_id=team_id, period=period).first()
                dates = ((parent['开始日期'], parent['结束日期']) if parent else
                         tuple(day.isoformat() for day in (goal or m.RevenueGoal(period=period)).effective_dates))
                if (row['开始日期'], row['结束日期']) != dates:
                    errors.append(f'{row.get("_sheet", "CSV")} · 第{row.get("_row", "?")}行 · {row["业务组/目标单元"]}：目标期限必须与所属团队一致。')
    return clean, errors


def baseline(kind, period, ids):
    if kind == 'personnel_budget':
        records = m.PersonnelBudgetVersion.objects.filter(department_id__in=ids, year=period.month.year)
    elif kind == 'revenue_goals':
        entries = m.RevenueUnit.objects.filter(pk__in=ids)
        teams = {row.pk if row.is_team or not row.parent_id else row.parent_id for row in entries}
        return {str(team): snapshot(m.RevenueUnit.objects.get(pk=team), period) for team in sorted(teams)}
    elif kind == 'staffing_approved':
        sources = approvals_for(m.StaffingDepartment.objects.filter(pk__in=ids), period)
        records = m.StaffingApproval.objects.filter(pk__in=[row.pk for row in sources.values()])
    else:
        model = m.StaffingMeasurement if kind == 'staffing_inputs' else m.StaffingApproval
        records = model.objects.filter(department_id__in=ids, period=period)
    return json.loads(json.dumps(list(records.order_by('pk').values()), default=str))


def directory_state(user, kind, period, ids):
    directory = units(user) if kind == 'revenue_goals' else departments(user, period)
    if any(str(key) not in directory for key in ids):
        raise ValidationError('业务单元已停用或授权已变化，请重新上传。')
    fields = ['pk', 'name', 'parent_id', 'is_team', 'department_targets_enabled'] if kind == 'revenue_goals' else [
        'pk', 'name', 'team_id', 'group', 'revenue_unit_id', 'method']
    state = [{field: getattr(directory[str(key)], field) for field in fields} for key in sorted(ids)]
    if kind == 'revenue_goals':
        paths = goal_paths(directory)
        for row in state:
            row['hierarchy'] = paths[str(row['pk'])]
    return state


def preview_metadata(user, raw, kind, period, version):
    checked, errors = validate(user, raw, kind, period, version)
    total = sum((Decimal(row['年度合计']) for row in checked), Decimal(0)) if kind == 'personnel_budget' else None
    if total is not None and total > Decimal('90071992547409.91'):
        errors.append('预算合计超出图表可精确展示的金额范围，请核对金额和单位。')
    ids = {row['_id'] for row in checked if row['_id'] is not None}
    if kind == 'revenue_goals':
        ids.update(row['_team_id'] for row in checked if row['_id'] is None)
    ids = sorted(ids)
    metadata = {'period_id': period.pk, 'version': version, 'year': period.month.year,
                'ids': ids, 'baseline': baseline(kind, period, ids),
                'directory': directory_state(user, kind, period, ids),
                'preview_rows': checked,
                'total': str(total) if total is not None else ''}
    return metadata, errors


def preview(user, upload, kind, period, version):
    if kind == 'staffing_budget':
        from .planning_bundle import preview as bundle_preview
        return bundle_preview(user, upload, period, version)
    raw = read_rows(upload, kind)
    metadata, errors = preview_metadata(user, raw, kind, period, version)
    return m.ImportBatch.objects.create(owner=user, kind=kind, filename=upload.name[:200], rows=raw,
                                       metadata=metadata, errors=errors)


@transaction.atomic
def commit(user, batch_id):
    batch = m.ImportBatch.objects.select_for_update().filter(pk=batch_id, owner=user, kind__in=LABELS).first()
    if not batch:
        raise ValidationError('导入批次不存在或不属于当前账号。')
    period = m.Period.objects.select_for_update().get(pk=batch.metadata['period_id'])
    ids = batch.metadata['ids']
    model = m.RevenueUnit if batch.kind == 'revenue_goals' else m.StaffingDepartment
    list(model.objects.select_for_update().filter(pk__in=ids).order_by('pk'))
    state = directory_state(user, batch.kind, period, ids)
    if state != batch.metadata['directory']:
        raise ValidationError('业务单元资料已变化，请重新上传。')
    if batch.committed:
        return batch
    if batch.errors:
        raise ValidationError('本批次校验未通过，不能保存。')
    if batch.kind == 'staffing_budget':
        from .planning_bundle import commit as bundle_commit
        return bundle_commit(user, batch, period)
    if baseline(batch.kind, period, ids) != batch.metadata['baseline']:
        raise ValidationError('数据已被其他操作更新，请重新上传并核对预览。')
    checked, errors = validate(user, batch.rows, batch.kind, period, batch.metadata['version'])
    if errors:
        raise ValidationError(errors)
    if batch.kind == 'revenue_goals':
        fields = ['_id', '_team_id', '_decision']
        expected = [[row.get(key) for key in fields] for row in batch.metadata['preview_rows']]
        resolved = [[row.get(key) for key in fields] for row in checked]
        if expected != resolved:
            raise ValidationError('新增或更新的识别结果已变化，请重新上传并核对预览。')
    if batch.kind == 'personnel_budget':
        for key in ids:
            m.PersonnelBudgetVersion.objects.create(department_id=key, year=period.month.year,
                version=batch.metadata['version'], rows=[row for row in checked if row['_id'] == key], batch=batch)
    elif batch.kind == 'revenue_goals':
        directory = units(user)
        for row in checked:
            if row['_id'] is not None:
                continue
            team = directory[str(row['_team_id'])]
            previous = snapshot(team, period)
            entry = m.RevenueUnit(name=row['业务组/目标单元'], parent=team)
            entry.full_clean()
            entry.save()
            department = m.StaffingDepartment(name=entry.name, team=team,
                group=row['部门/事业部'], revenue_unit=entry, method='revenue')
            department.full_clean()
            department.save()
            if not team.department_targets_enabled:
                team.department_targets_enabled = True
                team.save(update_fields=['department_targets_enabled'])
            m.Audit.objects.create(user=user, action='Excel新增部门/小组', detail={
                'batch': batch.pk, 'team': team.pk, 'unit': entry.pk, 'department': department.pk,
                'group': department.group, 'name': department.name, 'period': period.pk})
            record_revision(user, team, period, previous, 'Excel新增部门/小组')
            row.update(_id=entry.pk, 目标单元编号=str(entry.pk))
            directory[str(entry.pk)] = entry
        checked.sort(key=lambda row: not directory[str(row['_id'])].is_team)
        for row in checked:
            entry = directory[str(row['_id'])]
            post = {'start_date': row['开始日期'], 'end_date': row['结束日期'],
                    f'value_{entry.pk}': row['营收目标'], f'per_capita_{entry.pk}': row['人均营收目标']}
            save_values(SimpleNamespace(user=user, POST=post), period, [entry],
                        action=f'Excel导入经营目标 {batch.metadata["version"]}')
        batch.metadata['preview_rows'] = checked
        batch.metadata['ids'] = sorted(set(ids) | {row['_id'] for row in checked})
        batch.metadata['directory'] = directory_state(user, batch.kind, period, batch.metadata['ids'])
    else:
        for row in checked:
            form = (StaffingMeasurementForm if batch.kind == 'staffing_inputs' else StaffingApprovalForm)(row['_values'])
            if not form.is_valid():
                raise ValidationError('数据已变化，请重新上传。')
            (measure_staffing if batch.kind == 'staffing_inputs' else save_approval)(user, form.cleaned_data)
    batch.committed = True
    batch.save(update_fields=['committed', 'metadata'])
    m.Audit.objects.create(user=user, action='确认Excel导入', detail={
        'batch': batch.pk, 'kind': batch.kind, 'version': batch.metadata['version'],
        'period': str(period), 'rows': len(checked)})
    return batch


def saved_budgets(user, year, version='', *, period=None):
    directory = [row['id'] for row in department_directory(user, period, shared=True)]
    records = m.PersonnelBudgetVersion.objects.filter(department_id__in=directory, year=year).select_related('department', 'batch').order_by('-pk')
    if version:
        records = records.filter(version=version)
    latest = {}
    for row in records:
        latest.setdefault(row.department_id, row)
    return list(latest.values())


def before_cells(batch):
    if batch.kind == 'staffing_budget':
        return [[f'{LABELS[kind]} / {name}', value]
                for kind, metadata in batch.metadata['parts'].items()
                for name, value in before_cells(SimpleNamespace(kind=kind, metadata=metadata))]
    before = batch.metadata['baseline']
    names = {entry['pk']: entry['name'] for entry in batch.metadata['directory']}
    result = []
    if batch.kind == 'revenue_goals':
        hierarchy = {entry['pk']: entry.get('hierarchy') for entry in batch.metadata['directory']}
        for rows in before.values():
            for row in rows:
                if row['unit_id'] in names:
                    path = hierarchy.get(row['unit_id'])
                    name = ' / '.join(path[label] for label in ['团队', '部门/事业部', '业务组/目标单元']) if path else row['name']
                    result.append([name, f"营收：{row['value'] or '未填写'}；人均营收：{row['per_capita_value'] or '未填写'}；"
                                   f"期限：{row['start_date']} 至 {row['end_date']}"])
    else:
        for row in before:
            name = names[row['department_id']]
            if batch.kind == 'personnel_budget':
                total = sum((Decimal(item['年度合计']) for item in row['rows']), Decimal(0))
                result.append([name, f"版本 {row['version']} · 年度合计 {total:.2f} 元"])
            elif batch.kind == 'staffing_approved':
                result.append([name, f"核定编制：{row['headcount']} 人；依据：{row['basis']}"])
            else:
                labels = {'business_people': '业务人数', 'support_ratio': '支撑比例（%）',
                          'work_hours': '总标准工时', 'person_hours': '单人可用工时', 'attendance': '出勤率（%）'}
                inputs = '；'.join(f'{labels[key]}：{value}' for key, value in row['inputs'].items() if key in labels)
                result.append([name, inputs + '；依据：' + row['basis']])
    return result
