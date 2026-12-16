"""Prepare annual budget inputs from the selected month's staffing roster."""
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
from itertools import groupby
import json

from django import forms
from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Count
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font

from . import models as m, planning_uploads as uploads
from .staffing_approvals import approvals_for
from .staffing_people import department_directory
from .workbook_styles import INPUT_FILL, REFERENCE_FILL, mark_columns


REFS = ['小组核定', '小组在岗', '小组空缺']
PATH = ['团队', '部门/事业部', '业务组']
INPUTS = ['岗位名称', '职级', '现有在编', '计划招聘人数', '在编月实际薪酬合计', '职级薪酬中位值',
          '社保公积金费率', '福利预算', '招聘预算']
STAMP = '下载时记录'
SALT = 'annual-roster-budget'
RESULTS = ['年度工资', '年度企业社保公积金', '年度合计']
AMOUNT_FORMAT = '#,##0.00'
def add_legend(sheet, note):
    sheet.append(['手工填写 / 按需调整', '系统带出', '自动计算', note])
    for cell, fill in zip(sheet[1], (INPUT_FILL, REFERENCE_FILL, REFERENCE_FILL)):
        cell.fill = fill
        cell.font = Font(bold=True, color='203650')
        cell.alignment = Alignment(horizontal='center', vertical='center')
    sheet.row_dimensions[1].height = 25


def budget_summary(book, paths, formulas):
    sheet = book.create_sheet('年度预算汇总')
    add_legend(sheet, '本页自动汇总，无需填写')
    sheet.freeze_panes = 'D3'
    sheet.append([*PATH, *RESULTS[:2], '福利预算', '招聘预算', '年度合计', '业务组编号'])
    sheet.column_dimensions['I'].hidden = True
    source = "'人员预算'!"
    codes = source + '$P$3:$P$5002'
    totals = source + '$T$3:$T$5002'
    ordered = sorted(paths, key=lambda p: (p['team'], p['group'], p['name']))
    for (team, division), groups in groupby(ordered, key=lambda p: (p['team'], p['group'])):
        first = sheet.max_row + 1
        for group in groups:
            sheet.append([team, division, group['name'], None, None, None, None, None, str(group['id'])])
            n = sheet.max_row
            for output, col in zip('DEFG', 'RSNO'):
                formulas.append((sheet[f'{output}{n}'], f'=SUMIF({codes},$I{n},{source}${col}$3:${col}$5002)'))
            pending = f'COUNTIFS({codes},$I{n},{totals},"待填写")'
            priced = f'COUNTIFS({codes},$I{n},{totals},">=0",{totals},"<>")'
            formulas.append((sheet[f'H{n}'], f'=IF(OR({pending}>0,{priced}=0),"待填写",SUM(D{n}:G{n}))'))
        last = sheet.max_row
        sheet.append([team, division, '部门小计'])
        for col in 'DEFGH':
            cells = f'{col}{first}:{col}{last}'
            formula = f'SUM({cells})'
            if col == 'H':
                formula = f'IF(COUNTIF({cells},"待填写"),"待填写",{formula})'
            formulas.append((sheet[f'{col}{last+1}'], '=' + formula))
    mark_columns(sheet, reference={cell.value for cell in sheet[2]}, header_row=2)
    sheet.sheet_properties.tabColor = '475569'
    for row in sheet.iter_rows(min_row=3):
        for cell in row:
            if 4 <= cell.column <= 8:
                cell.number_format = AMOUNT_FORMAT


def digest(rows):
    # Order is immaterial when a user sorts the worksheet.
    values = sorted(tuple(uploads.text(r.get(k)) for k in INPUTS) for r in rows)
    return sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def group_inputs(user, period, paths, *, from_roster=False):
    ids = [r['id'] for r in paths]
    rosters = {r.department_id: r for r in m.StaffingRoster.objects.filter(period=period, department_id__in=ids)}
    positions = defaultdict(dict)
    for row in m.StaffingMember.objects.filter(roster__period=period, roster__department_id__in=ids,
            left_on__isnull=True).values('roster__department_id', 'position', 'salary_grade'
            ).annotate(n=Count('pk')).order_by('position', 'salary_grade'):
        positions[row['roster__department_id']][row['position'], row['salary_grade']] = row['n']
    approved = approvals_for(ids, period)
    saved = {r.department_id: r for r in uploads.saved_budgets(user, period.month.year, period=period)}
    for path in paths:
        pk = path['id']
        roster = rosters.get(pk)
        counts = positions[pk] if not roster or roster.people_initialized else {
            (position, ''): count for position, count in roster.positions.items()}
        known = bool(roster and (roster.people_initialized or counts))
        actual = sum(counts.values()) if known else None
        quota = approved[pk].headcount if pk in approved else None
        vacant = max(0, quota - actual) if actual is not None and quota is not None else None
        previous = saved.get(pk)
        if previous and not from_roster:
            rows = [dict(r, 计划招聘人数=int(r['编制数']) - int(r['现有在编'])) for r in previous.rows]
        else:
            rows = [dict(岗位名称=position, 职级=grade, 现有在编=count)
                    for (position, grade), count in counts.items() if count]
            if not rows or vacant:
                rows.append(dict(现有在编=0 if known else None))
            for row in rows:
                row.update(计划招聘人数=0, 社保公积金费率='0.285', 福利预算=0, 招聘预算=0)
        for row in rows:
            for field in INPUTS[2:]:
                if row.get(field) in (None, ''):
                    continue
                amount = Decimal(row[field])
                row[field] = int(amount) if amount == int(amount) else float(amount)
        yield path, quota, actual, vacant, previous, rows


def workbook(user, period, *, from_roster=False):
    paths = department_directory(user, period)
    book = Workbook()
    sheet = book.active
    sheet.title = '人员预算'
    add_legend(sheet, '浅蓝色按需填写，浅灰色无需填写。有在编人员填月薪合计，有招聘计划填职级月薪中位值。')
    headers = [*PATH, *REFS, *INPUTS, '业务组编号', STAMP, *RESULTS]
    sheet.append(headers)
    sheet.freeze_panes = 'D3'
    sheet['F2'].comment = Comment('小组空缺仅作参考，招聘人数按本次计划填写。', 'HECI Team')
    sheet['H2'].comment = Comment('填写薪酬职级。同一岗位有多个职级时分行填写人数及月薪合计。', 'HECI Team')
    sheet['J2'].comment = Comment('同岗位同职级直接填计划招聘人数。新增岗位或职级请复制同组整行（含公式），再修改岗位、人数和金额。', 'HECI Team')
    sheet['K2'].comment = Comment('有在编人员时填写该行所有在编人员的月薪合计。', 'HECI Team')
    sheet['L2'].comment = Comment('计划招聘时填写一名新增人员的职级月薪中位值。', 'HECI Team')
    formulas = []
    for path, quota, actual, vacant, previous, rows in group_inputs(user, period, paths, from_roster=from_roster):
        pk = path['id']
        stamp = signing.dumps([period.pk, pk, previous.pk if previous else None, digest(rows)], salt=SALT)
        for i, row in enumerate(rows):
            sheet.append([path['team'], path['group'], path['name'], *([quota, actual, vacant] if i == 0 else [None]*3),
                          *(row.get(k) for k in INPUTS), str(pk), stamp])
            n = sheet.max_row
            blank = f'AND(G{n}="",H{n}="",I{n}+J{n}=0,K{n}="",L{n}="",N{n}+O{n}=0)'
            missing = f'OR(G{n}="",H{n}="",I{n}="",M{n}="",AND(I{n}>0,K{n}=""),AND(J{n}>0,L{n}=""))'
            wages = f'(IF(K{n}="",0,K{n})+J{n}*IF(L{n}="",0,L{n}))*12'
            formulas.extend([
                (sheet[f'R{n}'], f'=IF({blank},"",IF({missing},"待填写",{wages}))'),
                (sheet[f'S{n}'], f'=IF(ISNUMBER(R{n}),ROUND(R{n}*M{n},2),R{n})'),
                (sheet[f'T{n}'], f'=IF(ISNUMBER(R{n}),R{n}+S{n}+N{n}+O{n},R{n})'),
            ])
            for col in 'RST':
                sheet[f'{col}{n}'].number_format = AMOUNT_FORMAT
    sheet.column_dimensions['Q'].hidden = True
    sheet.auto_filter.ref = f'A2:T{sheet.max_row}'
    mark_columns(sheet, reference=[*PATH, *REFS, '业务组编号', STAMP, *RESULTS], prefilled=['岗位名称'], header_row=2)
    budget_summary(book, paths, formulas)
    return uploads.formatted_workbook(book, formulas=formulas, header_row=2)


def changed_rows(raw, user, period):
    grouped = defaultdict(list)
    for row in raw:
        grouped[row.get('业务组编号')].append(row)
    latest = {r.department_id: r.pk for r in uploads.saved_budgets(user, period.month.year, period=period)}
    result = []
    count_field = forms.IntegerField(min_value=0, max_value=100000)
    for code, rows in grouped.items():
        stamps = {r[STAMP] for r in rows if r.get(STAMP)}
        if len(stamps) > 1:
            raise ValidationError('同一小组的记录来自不同模板，请重新下载。')
        if stamps:
            try:
                month_id, pk, saved_id, original = signing.loads(stamps.pop(), salt=SALT)
            except signing.BadSignature:
                raise ValidationError('下载记录无效，请重新下载。')
            if month_id != period.pk or str(pk) != code:
                raise ValidationError('模板月份或小组编号不符，请重新下载。')
            if digest(rows) == original:
                continue
            if latest.get(pk) != saved_id:
                raise ValidationError('下载后已有新的小组预算，请重新下载。')
        for row in rows:
            if (not any(row.get(k) for k in ('岗位名称', '职级', '在编月实际薪酬合计', '职级薪酬中位值'))
                    and all(row.get(k) in ('', '0') for k in ('现有在编', '计划招聘人数', '福利预算', '招聘预算'))):
                continue
            try:
                people = count_field.clean(row.get('现有在编'))
                hires = count_field.clean(row.get('计划招聘人数') or 0)
            except ValidationError as exc:
                raise ValidationError(f'人员预算第{row["_row"]}行：请核对现有在编和计划招聘人数。') from exc
            result.append({k: v for k, v in row.items() if k not in [STAMP, *REFS, *RESULTS]} | {'编制数': str(people + hires)})
    return result
