from collections import Counter, defaultdict
import json

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

from . import models as m
from .personnel import can_register
from .planning_uploads import formatted_workbook, read_rows, text
from .staffing_history import dated_states, effective_day, member_state, prepare_day, save_day
from .staffing_employees import basic_employee
from .staffing_people import MemberForm, department_directory, open_period, sync_positions
from .workbook_styles import REFERENCE_FILL, add_fill_instructions, mark_columns, mark_reference_sheet


KIND = 'staffing_members'
FIELDS = {'姓名': 'name', '岗位': 'position', '工号': 'employee_number',
          '业务等级': 'business_level', '薪酬职级': 'salary_grade'}
HEADERS = ['小组归属', *FIELDS]
BASELINE = '下载时记录'
LEVEL_COLUMNS = ('业务等级', '薪酬职级')
REFERENCE_COLUMNS = len(HEADERS) - len(LEVEL_COLUMNS)


def group_choices(user, period, day):
    active = set(m.StaffingDepartment.objects.filter(is_active=True).values_list('pk', flat=True))
    return {f"{row['team']} / {row['group'] or '未分部门'} / {row['name']}（#{row['id']}）": row
            for row in department_directory(user, period, as_of=day) if row['id'] in active}


def row_stamp(day, period, values):
    values = list(map(text, values))
    if len(values) == len(HEADERS) and not values[-1]:
        values.pop()
    payload = [day.isoformat(), period.pk, *values]
    return salted_hmac(KIND, json.dumps(payload, ensure_ascii=False), algorithm='sha256').hexdigest()


def workbook(choices, period, day, *, can_edit_levels):
    book = Workbook()
    sheet = book.active
    sheet.title = '成员花名册'
    sheet.append([*HEADERS, BASELINE])
    rosters = {r.department_id: r for r in m.StaffingRoster.objects.filter(
        period=period, department_id__in=[g['id'] for g in choices.values()])}
    states = dated_states(list(rosters.values()), day)
    editable_rows = set()
    for path, group in choices.items():
        roster = rosters.get(group['id'])
        if roster and roster.pk in states:
            for person in states[roster.pk]['people']:
                values = [path, person['name'], person.get('position', ''), person.get('employee_number', ''),
                          person.get('level', ''), person.get('salary_grade', '')]
                stamp = signing.dumps([day.isoformat(), period.pk, person['id'], person.get('version', 0),
                                       list(map(text, values))], salt=KIND)
                sheet.append([*values, stamp])
                if can_edit_levels and states[roster.pk]['editable']:
                    editable_rows.add(sheet.max_row)
    if sheet.max_row == 1:
        for line in range(2, 22):
            sheet.cell(line, len(HEADERS))
    sheet.column_dimensions['G'].hidden = True
    catalog = book.create_sheet('小组目录')
    catalog.append(['团队 / 部门 / 小组'])
    for path in choices:
        catalog.append([path])
    mark_reference_sheet(catalog)
    book.defined_names.add(DefinedName('GroupPaths', attr_text=f"'小组目录'!$A$3:$A${max(catalog.max_row, 3)}"))
    for column, formula in [('A', 'GroupPaths'), ('E', '"L0,L1,L2,L3,L4"')]:
        validation = DataValidation(type='list', formula1=formula, allow_blank=True)
        sheet.add_data_validation(validation)
        validation.add(f'{column}2:{column}5001')
    sheet.column_dimensions['D'].number_format = '@'
    mark_columns(sheet, reference=[BASELINE])
    for line, row in enumerate(sheet.iter_rows(min_row=2), 2):
        if row[-1].value:
            for cell in row[:REFERENCE_COLUMNS] if line in editable_rows else row:
                cell.fill = REFERENCE_FILL
    guide = book.create_sheet('说明')
    guide.append(['成员花名册'])
    add_fill_instructions(guide)
    guide.append(['已有成员可修改蓝色的业务等级和薪酬职级。灰色列保留原值。'])
    guide.append(['新增成员请在空白行填写，并从下拉菜单选择小组归属。'])
    guide.append(['填写薪酬职级后，人员预算可按小组、岗位、薪酬职级带出在编人数。'])
    guide.append(['「小组目录」由系统生成，仅供核对，无需填写。'])
    return formatted_workbook(book, widths={'A': 62})


def clean_values(row, labels):
    values = {}
    for label in labels:
        field = FIELDS[label]
        try:
            if row.get(label, '').startswith('='):
                raise ValidationError('请填写实际值。')
            values[field] = MemberForm.base_fields[field].clean(row.get(label))
        except ValidationError as exc:
            raise ValidationError(f'{label}：{"、".join(exc.messages)}') from exc
    return values


def preview(rows, choices, period, day, *, can_edit_levels):
    names, numbers = defaultdict(list), {}
    peers = m.StaffingMember.objects.filter(roster__period=period).filter(
        Q(name__in={row['姓名'] for row in rows}) |
        Q(employee_number__in={row['工号'] for row in rows if row['工号']}))
    for member in peers.select_related('roster'):
        names[member.name].append(member)
        if member.employee_number:
            numbers.setdefault(member.employee_number, set()).add(member.name)
    seen_names, seen_numbers, seen_members = set(), set(), set()
    additions, updates, counts, skipped, errors = [], [], {}, [], []
    for row in rows:
        line, path = row['_row'], row['小组归属']
        try:
            if path not in choices:
                raise ValidationError('请选择当前公司有权维护的小组完整归属。')
            group_id = choices[path]['id']
            totals = counts.setdefault(path, {'new': 0, 'updated': 0, 'skip': 0})
            stamp = row.get(BASELINE)
            if stamp:
                current = [row[k] for k in HEADERS]
                if ':' not in stamp:
                    if not constant_time_compare(stamp, row_stamp(day, period, current)):
                        raise ValidationError('请重新下载花名册后修改蓝色列。')
                else:
                    try:
                        stamp_day, stamp_period, member_id, version, original = signing.loads(stamp, salt=KIND)
                    except signing.BadSignature as exc:
                        raise ValidationError('下载记录无效，请重新下载花名册。') from exc
                    if stamp_day != day.isoformat() or stamp_period != period.pk:
                        raise ValidationError('花名册日期不符，请重新下载。')
                    if current[:REFERENCE_COLUMNS] != original[:REFERENCE_COLUMNS]:
                        raise ValidationError('请保留灰色列原值。')
                    if member_id in seen_members:
                        raise ValidationError('已有成员行重复，请核对。')
                    seen_members.add(member_id)
                    if current != original:
                        if not can_edit_levels:
                            raise ValidationError('已有成员等级仅限授权的 HR 专员、HRBP 或管理员修改。')
                        member = next((person for person in names[row['姓名']] if person.pk == member_id), None)
                        if (member is None or member.left_on or member.version != version or
                                member.roster.department_id != group_id):
                            raise ValidationError('该成员资料已有更新，请重新下载花名册。')
                        updates.append(dict(line=line, group_id=group_id, member_id=member_id,
                                            version=version, values=clean_values(row, LEVEL_COLUMNS)))
                        totals['updated'] += 1
                        continue
                totals['skip'] += 1
                skipped.append(f'第{line}行 · {row["姓名"]}')
                continue
            values = clean_values(row, FIELDS)
            name, number = values['name'], values['employee_number']
            if name in seen_names or number and number in seen_numbers:
                raise ValidationError('表中姓名或工号重复，请核对；确有同名人员可通过「补充人员」填写身份证号区分。')
            seen_names.add(name)
            if number:
                seen_numbers.add(number)
                if numbers.get(number, {name}) != {name}:
                    raise ValidationError('本月已有其他姓名使用该工号，请核对。')
            if names[name]:
                existing = names[name][0]
                if (len(names[name]) != 1 or existing.left_on or existing.roster.department_id != group_id or
                        any(value and getattr(existing, field) != value for field, value in values.items())):
                    raise ValidationError('本月已有同名记录且资料或归属不符，请到人员名单核对。')
                totals['skip'] += 1
                skipped.append(f'第{line}行 · {name}')
            else:
                totals['new'] += 1
                additions.append(dict(line=line, group_id=group_id, values=values))
        except ValidationError as exc:
            errors.append(f'第{line}行：{"、".join(exc.messages)}')
    positions = defaultdict(Counter)
    for row in additions:
        positions[row['group_id']][row['values']['position'] or '岗位待确认'] += 1
    changed_groups = set(positions) | {row['group_id'] for row in updates}
    for roster in m.StaffingRoster.objects.filter(period=period, department_id__in=changed_groups).annotate(
            latest=Max('days__day')).select_related('department'):
        if day < (roster.latest or roster.as_of):
            errors.append(f'{roster.department.name}已有较晚的花名册快照，请核对日期。')
        if not roster.people_initialized and any(roster.positions.values()) and positions[roster.department_id] != Counter(roster.positions):
            errors.append(f'{roster.department.name}已有岗位汇总，请一次补齐该组人员，并核对各岗位人数。')
    return additions, updates, counts, skipped, errors


def register(user, period, day, additions, updates, choices, batch):
    groups = {row['id']: row for row in choices.values()}
    by_group, updates_by_group = defaultdict(list), defaultdict(dict)
    for row in additions:
        by_group[row['group_id']].append(row['values'])
    for row in updates:
        updates_by_group[row['group_id']][row['member_id']] = row
    actor = user.get_full_name() or user.username
    for department in m.StaffingDepartment.objects.filter(pk__in=by_group.keys() | updates_by_group.keys()).order_by('pk'):
        roster, _ = m.StaffingRoster.objects.get_or_create(period=period, department=department, defaults={
            'first_organization': groups[department.pk]['group'], 'as_of': day, 'source': batch.filename})
        prepare_day(roster, day)
        members = [m.StaffingMember(roster=roster, **values) for values in by_group[department.pk]]
        for member in members:
            member.employee, _ = basic_employee(member, user=user)
        m.StaffingMember.objects.bulk_create(members)
        pending = updates_by_group[department.pk]
        changed = list(roster.members.select_for_update().filter(pk__in=pending, left_on__isnull=True).order_by('pk'))
        audits = []
        if len(changed) != len(pending):
            raise ValidationError('人员名单已有更新，请重新下载花名册。')
        for member in changed:
            row = pending[member.pk]
            if member.version != row['version']:
                raise ValidationError('人员资料已有更新，请重新下载花名册。')
            before = member_state(member)
            for field, value in row['values'].items():
                setattr(member, field, value)
            member.version += 1
            audits.append(m.Audit(user=user, action='调整编制人员', detail=dict(
                member=member.pk, period=period.pk, effective_on=day.isoformat(), batch=batch.pk,
                actor_name=actor, before=before, after=member_state(member),
                change_kind='correction', reason='批量更新花名册等级')))
        if changed:
            m.StaffingMember.objects.bulk_update(changed, ['business_level', 'salary_grade', 'version'])
        if members:
            sync_positions(roster)
        save_day(roster, day)
        audits.extend(m.Audit(user=user, action='补充人员登记', detail={
            'member': member.pk, 'period': period.pk, 'effective_on': day.isoformat(), 'batch': batch.pk,
            'actor_name': actor, 'before': {}, 'after': member_state(member)}) for member in members)
        m.Audit.objects.bulk_create(audits)


@login_required
@require_http_methods(['GET', 'POST'])
def workspace(request):
    from .views import context
    if not (request.user.is_superuser or m.RevenueTeamAccess.objects.filter(user=request.user).exists()):
        raise PermissionDenied
    data = context(request, 'headcount')
    today = timezone.localdate()
    day = request.POST.get('date') or request.GET.get('date') or today.isoformat()
    data.update(today=today, day=day)
    try:
        with transaction.atomic():
            batch = None
            if request.method == 'POST' and 'batch' in request.POST:
                pk = forms.IntegerField(min_value=1).clean(request.POST['batch'])
                batch = get_object_or_404(m.ImportBatch.objects.select_for_update(), pk=pk, owner=request.user, kind=KIND)
                day = batch.metadata['day']
            day = forms.DateField().clean(day)
            data['day'] = day.isoformat()
            period = m.Period.objects.filter(month=day.replace(day=1)).first()
            if not period:
                raise ValidationError('请先建立花名册日期所在的月份。')
            effective_day(period, day)
            if request.method == 'POST':
                period = open_period(period)
            choices = group_choices(request.user, period, day)
            if not choices:
                raise ValidationError('请先登记部门和小组，或联系管理员授权所属团队。')
            data['ready'] = not period.closed
            if period.closed:
                raise ValidationError('该月份已关账。')
            can_edit_levels = can_register(request.user)
            if request.method == 'GET' and request.GET.get('download') == '1':
                response = HttpResponse(workbook(choices, period, day, can_edit_levels=can_edit_levels),
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                response['Content-Disposition'] = f'attachment; filename="staffing-members-{day}.xlsx"'
                return response
            if request.method == 'POST':
                if batch:
                    if batch.committed:
                        return redirect(reverse('staffing_planning') + f'?date={day}')
                    rows = batch.rows
                    list(m.StaffingDepartment.objects.select_for_update().filter(pk__in=batch.metadata['group_ids']).order_by('pk'))
                    choices = group_choices(request.user, period, day)
                else:
                    if not request.FILES.get('file'):
                        raise ValidationError('请选择填写后的花名册。')
                    rows = read_rows(request.FILES['file'], KIND)
                    rows = [{k: r.get(k, '') for k in ['_row', *HEADERS, BASELINE]} for r in rows]
                additions, updates, counts, skipped, errors = preview(rows, choices, period, day,
                    can_edit_levels=can_edit_levels)
                if errors:
                    raise ValidationError(errors)
                metadata = dict(day=day.isoformat(), lines=[r['line'] for r in additions],
                                group_ids=sorted({r['group_id'] for r in additions + updates}))
                if updates:
                    metadata['update_lines'] = [r['line'] for r in updates]
                if batch:
                    if batch.metadata != metadata:
                        raise ValidationError('预览后人员名单已变化，请重新上传核对。')
                    register(request.user, period, day, additions, updates, choices, batch)
                    batch.committed = True
                    batch.save(update_fields=['committed'])
                    results = []
                    if additions:
                        results.append(f'已登记 {len(additions)} 名成员')
                    if updates:
                        results.append(f'已更新 {len(updates)} 名成员')
                    messages.success(request, '，'.join(results) + '。')
                    return redirect(reverse('staffing_planning') + f'?date={day}')
                if additions or updates:
                    batch = m.ImportBatch.objects.create(owner=request.user, kind=KIND, rows=rows, metadata=metadata,
                        filename=request.FILES['file'].name[:200])
                data.update(batch=batch, counts=counts, skipped=skipped, new_count=len(additions),
                            update_count=len(updates))
    except ValidationError as exc:
        data['errors'] = exc.messages
    return render(request, 'workforce/member_registration.html', data)
