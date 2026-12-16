from copy import copy
from datetime import date, datetime
from io import BytesIO
import json
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from . import employee_profiles as profiles
from .company_scope import current_company_id
from .models import Employee, ImportBatch, Period
from .workbook_styles import add_fill_instructions, mark_columns


HEADERS = ['人员编号（勿改）', '部门（参考）', '岗位（参考）'] + [
    str(Employee._meta.get_field(field).verbose_name) for field in profiles.PROFILE_FIELDS]


@login_required
@never_cache
@require_http_methods(['GET'])
def download(request):
    profiles.require_hr(request.user)
    from .views import context
    data = context(request, 'employees')
    members = profiles.scoped_members(request.user).filter(roster__period=data['period'])
    employees = profiles.filtered_employees(request.user, request.GET, members).order_by('pk')
    selected = request.GET.getlist('selected')
    if selected:
        if any(not value.isdigit() for value in selected):
            raise Http404
        ids = {int(value) for value in selected}
        employees = employees.filter(pk__in=ids)
        if employees.count() != len(ids):
            raise Http404
    if not employees.exists() or employees.count() > 2000:
        data['errors'] = ['请筛选1至2000名已建档人员后再下载。']
        return render(request, 'workforce/employee_upload.html', data, status=400)
    snapshots = []
    for employee in employees:
        current = profiles.current_members(employee)
        snapshots.append(dict(id=employee.pk, values=profiles.profile_values(employee),
            department=current[0].roster.department.name if current else '',
            position=current[0].position if current else ''))
    batch = ImportBatch.objects.create(owner=request.user, kind='employee_export', rows=snapshots)
    book = Workbook()
    sheet = book.active
    sheet.title = '人员信息'
    sheet.append(HEADERS)
    for snapshot in snapshots:
        values = snapshot['values']
        sheet.append([str(snapshot['id']), snapshot['department'], snapshot['position']] + [
            dict(Employee._meta.get_field(field).choices or []).get(values[field], values[field])
            for field in profiles.PROFILE_FIELDS])
    sheet.freeze_panes = 'E2'
    sheet.auto_filter.ref = sheet.dimensions
    for index, field in enumerate(profiles.PROFILE_FIELDS, 4):
        choices = Employee._meta.get_field(field).choices
        if choices:
            validation = DataValidation(type='list', formula1='"' + ','.join(label for _, label in choices) + '"', allow_blank=True)
            sheet.add_data_validation(validation)
            validation.add(f'{sheet.cell(1, index).column_letter}2:{sheet.cell(1, index).column_letter}{sheet.max_row}')
    guide = book.create_sheet('填写说明')
    for row in [
        ['人员资料批量修改', '操作说明'],
        ['修改范围', '仅包含下载时筛选或勾选的已建档人员；少量修改可直接在人员维护页面编辑。'],
        ['填写方法', '只改需要调整的单元格。空白不修改；清除原值请填写【清空】。日期填写YYYY-MM-DD。'],
        ['人员识别', '请保留人员编号、表头和校验工作表。可删除无需修改的行，不会删除系统人员。'],
        ['部门与岗位', '仅供参考；调整请到人员维护中办理人事异动并填写生效日期。'],
        ['保存流程', '上传后核对差异和冲突，再确认生效。再次下载会取得系统当前资料。'],
        ['首次建档', '在人员维护的待建档名单中完善资料；本表不新增人员，不包含完整身份证号。'],
    ]:
        guide.append(row)
    add_fill_instructions(guide)
    marker = book.create_sheet('_校验')
    marker.cell(1, 1, signing.dumps(dict(batch=batch.pk, company=current_company_id()), salt='employee-export'))
    marker.sheet_state = 'hidden'
    for page in (sheet, guide):
        for cell in page[1]:
            cell.font = Font(color='FFFFFF', bold=True)
            cell.fill = PatternFill('solid', fgColor='36598D')
        for column in page.columns:
            page.column_dimensions[column[0].column_letter].width = 24
            for cell in column:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                    cell.number_format = '@'
    guide.column_dimensions['B'].width = 95
    mark_columns(sheet, reference=HEADERS[:3])
    output = BytesIO()
    book.save(output)
    response = HttpResponse(output.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="employee-profiles.xlsx"'
    return response


def read_upload(user, upload):
    if upload.size > 5 * 1024 * 1024 or not upload.name.lower().endswith('.xlsx'):
        raise ValidationError('请上传不超过5MB的xlsx人员编辑表。')
    try:
        with ZipFile(upload) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 30 * 1024 * 1024:
                raise ValidationError('工作簿过大，请分批上传。')
        upload.seek(0)
        book = load_workbook(upload, read_only=True, data_only=False)
        try:
            marker = signing.loads(book['_校验'].cell(1, 1).value or '', salt='employee-export')
            if marker['company'] != current_company_id():
                raise ValidationError('编辑表不属于当前公司，请切换到对应公司后上传。')
            source = get_object_or_404(ImportBatch, pk=marker['batch'], kind='employee_export')
            snapshots = {str(row['id']): row for row in source.rows}
            sheet = book['人员信息']
            if sheet.max_row > 2001 or sheet.max_column != len(HEADERS):
                raise ValidationError('最多上传2000名人员，请保留原有列。')
            if [cell.value for cell in next(sheet.iter_rows(max_row=1))] != HEADERS:
                raise ValidationError('人员信息表头已变化，请使用从人员维护下载的编辑表。')
            rows, errors, seen = [], [], set()
            for index, cells in enumerate(sheet.iter_rows(min_row=2), 2):
                if not any(cell.value is not None and cell.value != '' for cell in cells):
                    continue
                if any(cell.data_type == 'f' for cell in cells):
                    errors.append(f'第{index}行：请填入实际资料，不使用公式。')
                    continue
                values = [value.isoformat()[:10] if isinstance(value, (date, datetime)) else
                    str(value).strip() if value is not None else '' for value in (cell.value for cell in cells)]
                reference = values[0]
                if reference not in snapshots or reference in seen:
                    errors.append(f'第{index}行：人员编号重复或不在本次下载范围内，请重新下载。')
                    continue
                seen.add(reference)
                original = snapshots[reference]
                employee = get_object_or_404(profiles.visible_employees(user), pk=original['id'])
                if values[1:3] != [original['department'], original['position']]:
                    errors.append(f'第{index}行：部门、岗位为参考信息，调整请办理人事异动。')
                    continue
                proposed = dict(original['values'])
                for field, value in zip(profiles.PROFILE_FIELDS, values[3:]):
                    if not value:
                        continue
                    labels = {label: key for key, label in Employee._meta.get_field(field).choices or []}
                    proposed[field] = '' if value == '【清空】' else labels.get(value, value)
                form = profiles.ProfileForm(proposed | {'version': employee.version}, instance=copy(employee))
                if not form.is_valid():
                    errors.extend(f'第{index}行 · {form.fields[field].label if field in form.fields else "资料"}：{message}'
                        for field, field_errors in form.errors.items() for message in field_errors)
                    continue
                normalized = {field: str(form.cleaned_data[field] or '') for field in profiles.PROFILE_FIELDS}
                rows.append(dict(id=employee.pk, row=index, baseline=original['values'], values=normalized))
        finally:
            book.close()
    except (BadZipFile, ParseError, KeyError, ValueError, TypeError, OSError, signing.BadSignature):
        raise ValidationError('无法校验编辑表，请使用从人员维护下载的原表，并保留校验工作表。')
    if errors:
        raise ValidationError(errors[:30])
    if not rows:
        raise ValidationError('编辑表中没有人员记录。')
    return rows


def preview(user, batch):
    rows, reviewed, errors = [], {}, []
    for row in batch.rows:
        employee = get_object_or_404(profiles.visible_employees(user), pk=row['id'])
        changes = profiles.profile_changes(employee, row['baseline'], row['values'])
        reviewed[str(employee.pk)] = {change['field']: change['current'] for change in changes}
        if changes and not employee.identity_hash:
            errors.append(f'第{row["row"]}行：该员工缺少身份核验，请先打开员工档案补齐身份证号，再上传修改表。')
        if not any(change['conflict'] for change in changes):
            merged = profiles.merge_profile(employee, row['baseline'], row['values'], {}, {})
            form = profiles.ProfileForm(merged | {'version': employee.version}, instance=copy(employee))
            if not form.is_valid():
                errors.extend(f'第{row["row"]}行 · {form.fields[field].label if field in form.fields else "资料"}：{message}'
                    for field, field_errors in form.errors.items() for message in field_errors)
        rows.append(dict(id=employee.pk, name=employee.name, number=employee.number, row=row['row'], changes=changes))
    review_token = signing.dumps(dict(batch=batch.pk, user=user.pk, company=current_company_id(), values=reviewed),
        salt='employee-review', compress=True)
    return dict(batch=batch, preview_rows=rows, review_token=review_token, errors=errors,
        changed_count=sum(bool(row['changes']) for row in rows),
        unchanged_count=sum(not row['changes'] for row in rows),
        conflict_count=sum(change['conflict'] for row in rows for change in row['changes']))


@transaction.atomic
def commit(user, batch_id, token, choices):
    # 与在线编辑、人员异动统一锁顺序；整批成功或整批不写入。
    list(Period.objects.select_for_update().order_by('pk'))
    batch = get_object_or_404(ImportBatch.objects.select_for_update(), pk=batch_id, owner=user, kind='employee_upload')
    if batch.committed:
        return batch.metadata['changed']
    try:
        reviewed = signing.loads(token, salt='employee-review')
    except signing.BadSignature:
        raise ValidationError('预览已失效，请重新查看差异后确认。')
    if (reviewed['batch'], reviewed['user'], reviewed['company']) != (batch.pk, user.pk, current_company_id()):
        raise ValidationError('预览不属于当前批次，请重新上传。')
    ids = [row['id'] for row in batch.rows]
    employees = {employee.pk: employee for employee in Employee.objects.select_for_update().filter(pk__in=ids).order_by('pk')}
    prepared = []
    for row in batch.rows:
        employee = employees.get(row['id'])
        if employee is None:
            raise Http404
        profiles.require_employee_scope(user, employee)
        merged = profiles.merge_profile(employee, row['baseline'], row['values'], reviewed['values'].get(str(employee.pk), {}),
            {field: choices.get(f'choice_{employee.pk}_{field}') for field in profiles.PROFILE_FIELDS})
        form = profiles.ProfileForm(merged | {'version': employee.version}, instance=copy(employee))
        if not form.is_valid():
            raise ValidationError([f'第{row["row"]}行 · {form.fields[field].label if field in form.fields else "资料"}：{message}'
                for field, field_errors in form.errors.items() for message in field_errors])
        if merged != profiles.profile_values(employee):
            prepared.append((employee.pk, form.cleaned_data))
    for employee_id, values in prepared:
        profiles.save_profile(user, values, employee_id=employee_id)
    batch.committed = True
    batch.metadata = {'changed': len(prepared)}
    batch.save(update_fields=['committed', 'metadata'])
    return len(prepared)


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def upload(request, batch_id=None):
    profiles.require_hr(request.user)
    from .views import context
    data = context(request, 'employees')
    data['shared_test_data'] = False
    batch = get_object_or_404(ImportBatch, pk=batch_id, owner=request.user, kind='employee_upload') if batch_id else None
    status, errors = 200, []
    if request.method == 'POST':
        try:
            if batch:
                choices = request.POST
                if 'choices' in request.POST:
                    try:
                        choices = json.loads(request.POST['choices'])
                    except (ValueError, TypeError):
                        raise ValidationError('冲突处理信息无效，请重新选择。')
                    keys = {f'choice_{row["id"]}_{field}' for row in batch.rows for field in profiles.PROFILE_FIELDS}
                    if not isinstance(choices, dict) or any(key not in keys or value not in ('current', 'incoming') for key, value in choices.items()):
                        raise ValidationError('冲突处理信息无效，请重新选择。')
                changed = commit(request.user, batch.pk, request.POST.get('review', ''), choices)
                messages.success(request, f'已更新{changed}名人员。未修改的资料已保留，可重新下载核对。' if changed else '没有需要更新的资料，未重复写入。')
                return redirect('employees')
            if not request.FILES.get('file'):
                raise ValidationError('请选择从人员维护下载并修改的xlsx编辑表。')
            rows = read_upload(request.user, request.FILES['file'])
            batch = ImportBatch.objects.create(owner=request.user, kind='employee_upload', rows=rows,
                filename=request.FILES['file'].name[:200])
        except (ValidationError, IntegrityError) as exc:
            status = 409 if isinstance(exc, profiles.ProfileConflict) else 400
            errors = ['工号或身份与已有人员重复，请核对后重新上传。'] if isinstance(exc, IntegrityError) else exc.messages
    if batch:
        data.update(preview(request.user, batch))
        if data['errors'] and status == 200:
            status = 400
    data['errors'] = errors + data.get('errors', [])
    return render(request, 'workforce/employee_upload.html', data, status=status)
