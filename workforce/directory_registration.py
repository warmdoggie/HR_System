from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.worksheet.datavalidation import DataValidation

from . import models as m
from .planning_uploads import DIRECTORY_HEADERS, HEADERS, MEASUREMENT_FIELDS, formatted_workbook, measurement_values, read_rows, text
from .staffing_dashboard import department_rows
from .staffing_approvals import StaffingApprovalForm, approval_version, approvals_for, save_approval
from .staffing_measurement import MeasurementInputsForm, measure_staffing, measurement_details
from .workbook_styles import mark_columns


KIND = 'staffing_directory'
SHARED = '共享支持（无所属团队）'
MEASUREMENT_HEADERS = ['测算月份', *HEADERS['staffing_inputs'][2:]]
BASELINE = '下载时记录'
APPROVED = '核定编制（人）'
APPROVAL_BASIS = '核定依据'


def teams_for(user):
    teams = m.RevenueUnit.objects.filter(is_team=True)
    if not user.is_superuser:
        teams = teams.filter(pk__in=m.RevenueTeamAccess.objects.filter(user=user).values('team_id'))
    result = dict(teams.values_list('name', 'pk'))
    if user.is_superuser and SHARED not in result:
        result[SHARED] = None
    return result


def measurement_digest(values):
    return sha256(json.dumps([text(v) for v in values], ensure_ascii=False).encode()).hexdigest()


def estimate_formula(row):
    # General-format entries use percentage points (10), percentage-formatted entries use fractions (10%).
    def fraction(column):
        cell = f'{column}{row}'
        return f'IF(LEFT(CELL("format",{cell}),1)="P",{cell},{cell}/100)'

    ratio, attendance = fraction('G'), fraction('J')
    by_ratio = f'IF(AND(COUNT(F{row}:G{row})=2,F{row}>=0,{ratio}>=0,{ratio}<=1),ROUNDUP(F{row}*{ratio},0),"")'
    by_hours = (f'IF(AND(COUNT(H{row}:J{row})=3,H{row}>=0,I{row}>0,{attendance}>0,{attendance}<=1),'
                f'ROUNDUP(H{row}/(I{row}*{attendance}),0),"")')
    return f'=IFERROR(IF(E{row}="比例法",{by_ratio},IF(E{row}="工时法",{by_hours},"")),"")'


def workbook(teams, period):
    book = Workbook()
    sheet = book.active
    sheet.title = '登记名单'
    sheet.append([*DIRECTORY_HEADERS[:3], *MEASUREMENT_HEADERS[:-1], '测算编制（人）', APPROVED, '业务组编号', BASELINE])
    sheet['D1'].comment = Comment('已登记的小组默认带出所选月份，在原行补充即可。新增组只登记时，测算列留空。', 'HECI Team')
    sheet['A1'].comment = Comment('浅蓝色按需填写，浅灰色无需填写。已有小组保留原归属，新增小组另起一行填写。', 'HECI Team')
    sheet['E1'].comment = Comment('比例法填写业务人数和支撑比例，工时法填写总标准工时、单人可用工时和出勤率。已关联经营目标的组可留空。', 'HECI Team')
    methods = DataValidation(type='list', formula1='"比例法,工时法"', allow_blank=True)
    sheet.add_data_validation(methods)
    methods.add('E2:E5001')
    sheet['K1'].comment = Comment('比例法和工时法随本行参数自动计算。新增行可复制表尾空白行的测算公式。目标倒推组显示下载时经营目标对应的人数。', 'HECI Team')
    sheet['L1'].comment = Comment('已有正式核定时填写人数。尚未核定请留空，可先上传查看测算结果。', 'HECI Team')
    sheet.freeze_panes = 'D2'
    groups = scoped_groups(teams).filter(is_active=True).select_related('team').order_by('team__name', 'group', 'name', 'pk')
    details = {r['id']: r for r in department_rows(groups, period, m.Organization.objects.none())}
    month = str(period) if period else ''
    labels = dict(m.StaffingDepartment._meta.get_field('method').choices)
    formulas = []
    for group in groups:
        path = [group.team.name if group.team_id else SHARED, group.group, group.name]
        detail = details[group.pk]
        saved = detail['measurement']
        values = []
        for field in MEASUREMENT_FIELDS.values():
            raw = saved['inputs'].get(field)
            number = Decimal(raw) if raw not in ('', None) else None
            if number is not None:
                number = int(number) if number == int(number) else float(number)
            values.append(number)
        method = labels[saved['method']] if saved['source'] else ''
        cells = [month, method, *values]
        # Retain the legacy digest layout; omitted basis columns read back as empty.
        baseline = signing.dumps([str(group.pk), path, month, measurement_digest([*cells, '']), saved['version'],
                                  measurement_digest([detail['approved'], '']), detail['approval_version']], salt=KIND)
        sheet.append([*path, *cells, saved['suggested'], detail['approved'], str(group.pk), baseline])
        if not group.revenue_unit_id:
            row = sheet.max_row
            formulas.append((sheet[f'K{row}'], estimate_formula(row)))
    row = sheet.max_row + 1
    formulas.append((sheet[f'K{row}'], estimate_formula(row)))
    sheet.auto_filter.ref = sheet.dimensions
    sheet.column_dimensions['M'].hidden = True
    sheet.column_dimensions['N'].hidden = True
    mark_columns(sheet, reference=['测算编制（人）', '业务组编号', BASELINE], prefilled=DIRECTORY_HEADERS[:3])
    return formatted_workbook(book, formulas=formulas)


def scoped_groups(teams):
    scope = Q(team_id__in=[pk for pk in teams.values() if pk is not None])
    if None in teams.values():
        scope |= Q(team__isnull=True)
    return m.StaffingDepartment.objects.filter(scope)


def measurement_month(value):
    try:
        return date.fromisoformat(value + '-01' if len(value) == 7 else value).replace(day=1)
    except ValueError:
        return None


def preview_measurement(row, periods):
    period = periods.get(measurement_month(row.get('测算月份', '')))
    if not period:
        raise ValidationError('请填写系统已有的测算月份，例如 2026-12。')
    if period.closed:
        raise ValidationError(f'{period} 已关账，无法保存测算。')
    values = measurement_values(row)
    if not values['method']:
        raise ValidationError('测算方法请选择比例法或工时法，目标倒推组请将测算列留空。')
    form = MeasurementInputsForm(values)
    form.fields['basis'].required = False
    unused = [label for label, field in MEASUREMENT_FIELDS.items() if field not in form.parameters and row.get(label)]
    if unused:
        raise ValidationError(f'{row["测算方法"]}无需填写{"、".join(unused)}，请核对方法和参数。')
    if not form.is_valid():
        raise ValidationError('；'.join(f'{form.fields[key].label}：{"、".join(errors)}' for key, errors in form.errors.items()))
    result = measurement_details(values['method'], form.cleaned_data, basis=form.cleaned_data['basis'])
    return dict(period_id=period.pk, month=str(period), label=row['测算方法'], method=result['method'],
                inputs=result['inputs'], basis=result['basis'], suggested=result['suggested'], versions={})


def preview_approval(row, period, approvals, candidates, group):
    if not period or period.closed:
        raise ValidationError('请使用已建立且未关账的月份核定编制。')
    fields = StaffingApprovalForm.base_fields
    headcount = fields['headcount'].clean(row.get(APPROVED))
    basis = fields['basis'].clean(row[APPROVAL_BASIS]) if row.get(APPROVAL_BASIS) else ''
    saved = approvals[period.pk]
    versions = {str(g.pk): approval_version(saved.get(g.pk), period) for g in candidates}
    if '_approval_version' in row and row['_approval_version'] != versions.get(row['业务组编号']):
        raise ValidationError('下载后核定编制已更新，请重新下载名单核对。')
    source = saved.get(group.pk) if group else None
    if source and not source.is_demo and headcount < source.headcount:
        raise ValidationError('减少已生效的核定编制请提交减编申请。')
    if source and sum(source.position_headcounts.values()) > headcount:
        raise ValidationError('核定编制不能低于已核定的岗位名额合计。')
    return dict(period_id=period.pk, month=str(period), headcount=headcount, basis=basis, versions=versions)


def preview(rows, teams, matches, *, lock=False):
    # Compare exported rows with their download snapshot before applying ordinary import validation.
    changed, errors, unchanged = [], [], 0
    for row in rows:
        if row.get(BASELINE):
            try:
                code, original_path, month, digest, version, *approval_snapshot = signing.loads(row[BASELINE], salt=KIND)
            except signing.BadSignature:
                errors.append(f'第{row["_row"]}行：下载记录无效，请重新下载名单。')
                continue
            if code != row.get('业务组编号'):
                errors.append(f'第{row["_row"]}行：请保留原行业务组编号，新增小组请另起空白行。')
                continue
            same_measurement = measurement_digest(row.get(k) for k in MEASUREMENT_HEADERS) == digest
            approval_changed = bool(row.get(APPROVED) or row.get(APPROVAL_BASIS)) and (
                not approval_snapshot or measurement_digest([row.get(APPROVED), row.get(APPROVAL_BASIS)]) != approval_snapshot[0])
            if same_measurement and not approval_changed and original_path == [row.get(k, '') for k in DIRECTORY_HEADERS[:3]]:
                unchanged += 1
                continue
            row = dict(row, _original_path=original_path)
            if not approval_changed:
                row.update({APPROVED: '', APPROVAL_BASIS: ''})
            elif approval_snapshot:
                if month != row.get('测算月份'):
                    errors.append(f'第{row["_row"]}行：核定月份已变化，请下载对应月份的名单。')
                    continue
                row['_approval_version'] = approval_snapshot[1]
            if same_measurement:
                row.update(dict.fromkeys(MEASUREMENT_HEADERS[1:], ''))
            elif month and measurement_month(row.get('测算月份', '')) == measurement_month(month):
                row['_download_version'] = version
        changed.append(row)
    rows = changed
    measure_lines = {row['_row'] for row in rows if any(row.get(label) for label in MEASUREMENT_HEADERS[1:])}
    approval_lines = {row['_row'] for row in rows if row.get(APPROVED) or row.get(APPROVAL_BASIS)}
    dated_lines = measure_lines | approval_lines
    months = {measurement_month(row.get('测算月份', '')) for row in rows if row['_row'] in dated_lines}
    periods = m.Period.objects.filter(month__in=months).order_by('month')
    periods = {p.month: p for p in (periods.select_for_update() if lock else periods)}
    groups = scoped_groups(teams).filter(name__in={row.get('业务组', '') for row in rows})
    if lock:
        groups = groups.select_for_update()
    by_name = defaultdict(list)
    by_code = {}
    for group in groups.order_by('pk'):
        by_name[group.name].append(group)
        by_code[str(group.pk)] = group
    approvals = {p.pk: approvals_for(by_code.values(), p) for p in periods.values()} if approval_lines else {}
    versions = {(group_id, period_id): stamp.isoformat() for group_id, period_id, stamp in
                m.StaffingMeasurement.objects.filter(period__in=periods.values(), department_id__in=by_code)
                .values_list('department_id', 'period_id', 'updated_at')}
    team_names = {pk: name for name, pk in teams.items()}
    checked, unknown, seen = [], [], set()
    for row in rows:
        source, division, name = (row.get(key, '') for key in DIRECTORY_HEADERS[:3])
        line = row['_row']
        measurement = None
        if line in measure_lines:
            try:
                measurement = preview_measurement(row, periods)
            except ValidationError as exc:
                errors.append(f'第{line}行：{exc.messages[0]}')
                continue
        kept_empty_division = not division and row.get('_original_path', [None, None])[1] == ''
        if not source or not name or (not division and not kept_empty_division) or max(map(len, (source, division, name))) > 80:
            errors.append(f'第{line}行：请填写团队、部门和组名，每项最多80字。')
            continue
        team_id = teams.get(source, 'unknown')
        if source in matches:
            team_id = matches[source]
            if source in teams or (team_id != 'new' and team_id not in team_names):
                raise ValidationError('团队目录或权限已变化，请重新上传并核对预览。')
        target = team_names.get(team_id, source)
        code = row.get('业务组编号', '')
        candidates = by_name[name]
        if code:
            group = by_code.get(code)
            if not group or group.name != name:
                errors.append(f'第{line}行：业务组编号与组名不符或未获授权，请重新下载名单核对。')
                continue
            if '_original_path' in row and row['_original_path'] != [team_names[group.team_id], group.group, group.name]:
                errors.append(f'第{line}行：下载后小组归属已变化，请重新下载名单核对。')
                continue
            if measurement and '_download_version' in row and row['_download_version'] != versions.get((group.pk, measurement['period_id']), ''):
                errors.append(f'第{line}行：下载后该组的测算已更新，请重新下载名单核对。')
                continue
        if team_id == 'unknown':
            if source not in unknown:
                unknown.append(source)
            continue
        key = (target, name)
        if key in seen:
            errors.append(f'第{line}行：同一团队的小组重复，请核对。')
            continue
        seen.add(key)
        exact = next((g for g in candidates if g.team_id == team_id), None)
        if code and exact and exact.pk != by_code[code].pk:
            errors.append(f'第{line}行：目标团队已经有同名小组，请核对编号。')
            continue
        candidates = [by_code[code]] if code else [exact] if exact else candidates
        has_candidates = bool(candidates)
        if measurement:
            if any(g.revenue_unit_id for g in candidates) and (exact or code):
                errors.append(f'第{line}行：该组使用目标倒推法，请将测算列留空，在经营目标中维护目标。')
                continue
            candidates = [g for g in candidates if g.is_active and not g.revenue_unit_id]
            if code and not candidates:
                errors.append(f'第{line}行：该组已停用，无法保存测算。')
                continue
            measurement['versions'] = {str(g.pk): versions.get((g.pk, measurement['period_id']), '') for g in candidates}
        if exact and not exact.is_active:
            errors.append(f'第{line}行：目标团队的同名组已停用，请核对目录。')
            continue
        approval = None
        if line in approval_lines:
            try:
                period = periods.get(measurement_month(row.get('测算月份', '')))
                approval = preview_approval(row, period, approvals, candidates, by_code.get(code) or exact)
            except ValidationError as exc:
                errors.append(f'第{line}行：请核对核定编制。{exc.messages[0]}')
                continue
        options = []
        group_id = None
        decision = '登记入册'
        if exact and exact.group == division:
            group_id = exact.pk
            decision = '已登记，跳过' if exact.directory_confirmed else '确认已有归属'
            if exact.directory_confirmed and (approval or measurement):
                decision = '已有小组'
        elif has_candidates:
            decision = '核对归属'
            for g in candidates:
                current = f'{team_names[g.team_id]} / {g.group or "未分组"}'
                note = '目标组跨团队调整需同步维护经营目标。' if g.revenue_unit_id and g.team_id != team_id else ''
                options.append(dict(value=f'keep-{g.pk}', label=f'保留原归属 · {current}', current=current,
                                    source_team=g.team_id, note=note))
                if g.is_active and (not g.revenue_unit_id or g.team_id == team_id):
                    options.append(dict(value=f'move-{g.pk}', label=f'办理调整 · {current} → {target} / {division}'))
            if not exact and not code:
                options.append(dict(value='separate', label='登记为另一支同名小组'))
        checked.append(dict(line=line, team=target, team_id=team_id, division=division, name=name,
                            group_id=group_id, decision=decision, options=options))
        if measurement:
            checked[-1]['measurement'] = measurement
        if approval:
            checked[-1]['approval'] = approval
    for period in periods.values():
        references = {r['group_id']: r for r in checked if r['group_id'] and not r.get('measurement')
                      and r.get('approval', {}).get('period_id') == period.pk}
        if references:
            for detail in department_rows(m.StaffingDepartment.objects.filter(pk__in=references), period, m.Organization.objects.none()):
                references[detail['id']]['suggested'] = detail['suggested']
    state = dict(unknown=unknown, matches=matches, preview=checked)
    if unchanged:
        state['unchanged'] = unchanged
    if measure_lines:
        state['has_measurements'] = True
    if approval_lines:
        state['has_approvals'] = True
    return state, errors


def adjust_group(user, batch, group, target, division, day_text):
    try:
        day = date.fromisoformat(day_text)
    except (ValueError, TypeError):
        raise ValidationError('请选择归属调整的生效日期。')
    if day > timezone.localdate():
        raise ValidationError('生效日期不能晚于今天。')
    start = day.replace(day=1)
    if m.Period.objects.filter(month__gte=start, month__lte=timezone.localdate(), closed=True).exists():
        raise ValidationError('调整涉及已关账月份，请核对生效日期。')
    if m.Audit.objects.filter(action='调整小组归属', detail__department=group.pk,
                              detail__effective_on__gt=day.isoformat()).exists():
        raise ValidationError('该组已有更晚的归属调整，请核对生效日期。')
    original_division = m.StaffingRoster.objects.filter(department=group, period__month=start).values_list(
        'first_organization', flat=True).first()
    before = dict(team=group.team_id, team_name=group.team.name if group.team_id else None,
                  division=original_division or group.group)
    group.team_id, group.group, group.directory_confirmed = target, division, True
    group.full_clean()
    group.save(update_fields=['team', 'group', 'directory_confirmed'])
    m.StaffingWorksheet.objects.filter(department=group).update(team_id=target)
    m.StaffingRoster.objects.filter(department=group, period__month__gte=start).update(first_organization=division)
    m.Audit.objects.create(user=user, action='调整小组归属', detail={
        'batch': batch.pk, 'department': group.pk, 'name': group.name, 'effective_on': day.isoformat(),
        'before': before, 'after': dict(team=target, division=division)})


@transaction.atomic
def process(user, batch_id, form):
    batch = get_object_or_404(m.ImportBatch.objects.select_for_update(), kind=KIND, owner=user, pk=batch_id)
    if batch.committed:
        return
    teams = teams_for(user)
    if not teams:
        raise PermissionDenied
    old = batch.metadata
    if form.get('action') == 'review':
        batch.metadata, batch.errors = preview(batch.rows, teams, {})
        batch.save(update_fields=['metadata', 'errors'])
        return
    matches = dict(old.get('matches', {}))
    state, errors = preview(batch.rows, teams, matches, lock=True)
    if 'unknown' in old and (state != old or errors != batch.errors):
        raise ValidationError('目录、测算数据或团队权限已变化，请重新上传并核对预览。')
    if errors:
        raise ValidationError('请修正表中错误后重新上传。')
    if 'unknown' not in old and not state['unknown']:
        batch.metadata, batch.errors = state, errors
        batch.save(update_fields=['metadata', 'errors'])
        return
    if state['unknown']:
        if form.get('action') != 'match':
            raise ValidationError('请先核对名单中的团队。')
        choices = {str(pk): pk for pk in teams.values()}
        for index, name in enumerate(state['unknown']):
            value = form.get(f'team_{index}')
            if value == 'new' and user.is_superuser:
                matches[name] = 'new'
            elif value in choices:
                matches[name] = choices[value]
            else:
                raise ValidationError(f'请选择“{name}”对应的团队。')
        batch.metadata, batch.errors = preview(batch.rows, teams, matches)
        batch.save(update_fields=['metadata', 'errors'])
        return
    if form.get('action') == 'match':
        raise ValidationError('团队已核对，请查看最新预览。')
    created = {}
    for name, value in matches.items():
        if value == 'new':
            if not user.is_superuser:
                raise PermissionDenied
            created[name] = m.RevenueUnit.objects.create(name=name, is_team=True, created_in_staffing=True).pk
    handled = set()
    for row in state['preview']:
        target = created.get(row['team'], row['team_id'])
        group_id = row['group_id']
        action = ''
        if row['options']:
            choice = form.get(f'choice_{row["line"]}', '')
            if choice not in {item['value'] for item in row['options']}:
                raise ValidationError(f'请选择第{row["line"]}行“{row["name"]}”的处理方式。')
            row['decision'] = next(opt['label'] for opt in row['options'] if opt['value'] == choice)
            if choice != 'separate':
                action, group_id = choice.split('-')
                group_id = int(group_id)
        if group_id in handled:
            raise ValidationError('多行指向同一个已有小组，请核对名单。')
        if group_id is not None:
            handled.add(group_id)
        if action == 'move':
            day = form.get(f'date_{row["line"]}')
            adjust_group(user, batch, m.StaffingDepartment.objects.get(pk=group_id), target, row['division'], day)
            row['decision'] += f'（{day} 生效）'
        elif group_id is None:
            group_id = m.StaffingDepartment.objects.create(team_id=target, group=row['division'],
                name=row['name'], directory_confirmed=True).pk
        elif row['decision'] == '确认已有归属':
            m.StaffingDepartment.objects.filter(pk=group_id).update(directory_confirmed=True)
        estimate = row.get('measurement')
        if estimate:
            measure_staffing(user, dict(period=m.Period(pk=estimate['period_id']), department=m.StaffingDepartment(pk=group_id),
                action='save', method=estimate['method'], basis=estimate['basis'] or None,
                version=estimate['versions'].get(str(group_id), ''), **estimate['inputs']))
        approval = row.get('approval')
        if approval:
            save_approval(user, dict(period=m.Period(pk=approval['period_id']), department=m.StaffingDepartment(pk=group_id),
                headcount=approval['headcount'], basis=approval['basis'] or None, version=approval['versions'].get(str(group_id), '')))
        row.update(group_id=group_id, team_id=target, options=[])
    batch.metadata = state
    batch.committed = True
    batch.save(update_fields=['committed', 'metadata'])
    m.Audit.objects.create(user=user, action='批量登记现有部门和小组', detail={'batch': batch.pk, 'rows': len(state['preview'])})


@login_required
@require_http_methods(['GET', 'POST'])
def workspace(request):
    from .views import context
    teams = teams_for(request.user)
    if not teams:
        raise PermissionDenied('请联系管理员授权可维护的团队。')
    data = context(request, 'headcount')
    if request.method == 'GET' and request.GET.get('download') == '1':
        response = HttpResponse(workbook(teams, data['period']), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = 'attachment; filename="staffing-directory.xlsx"'
        return response
    pk = (request.POST if request.method == 'POST' else request.GET).get('batch')
    batch = None
    if pk:
        batch = get_object_or_404(m.ImportBatch.objects, kind=KIND, owner=request.user, pk=pk if pk.isdigit() else 0)
        visible = set(teams.values())
        if request.user.is_superuser:
            visible.add('new')
        if any(row['team_id'] not in visible or any(
                opt['source_team'] not in visible for opt in row.get('options', []) if 'source_team' in opt)
                for row in batch.metadata['preview']):
            raise PermissionDenied('该预览中的团队权限已变化，请重新上传。')
        if not batch.committed and 'unknown' not in batch.metadata:
            batch.metadata, batch.errors = preview(batch.rows, teams, {})
    if request.method == 'POST':
        try:
            if batch:
                process(request.user, batch.pk, request.POST)
            else:
                upload = request.FILES.get('file')
                if not upload:
                    raise ValidationError('请选择填写后的登记名单。')
                rows = read_rows(upload, KIND)
                state, errors = preview(rows, teams, {})
                batch = m.ImportBatch.objects.create(kind=KIND, owner=request.user, filename=upload.name[:200],
                    rows=rows, metadata=state, errors=errors)
            month_query = f'&month={data["period"]}' if data['period'] else ''
            return redirect(reverse('directory_registration') + f'?batch={batch.pk}' + month_query)
        except ValidationError as exc:
            messages.error(request, '；'.join(exc.messages))
        except IntegrityError:
            messages.error(request, '目录刚被更新，请重新上传并核对预览。')
    return render(request, 'workforce/directory_registration.html', dict(data, batch=batch, teams=teams, today=timezone.localdate()))
