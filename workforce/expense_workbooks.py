import io
from datetime import date, datetime
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from . import expenses, models as m
from .services import open_period, organizations
from .workbook_styles import add_fill_instructions, mark_columns, mark_reference_sheet


HEADERS = {
    '补充费用': ['费用单号', '发生日期', '归属部门编码', '科目编码', '费用总额', '分配方式', '说明', '版本'],
    '分摊明细': ['费用单号', '部门编码', '工号', '金额或比例'],
}
MODES = {'待分摊': 'pending', '均分': 'equal', '指定金额': 'amount', '指定比例': 'percent'}


def workbook(user, period, orgs):
    book = Workbook()
    guide = book.active
    guide.title = '说明'
    for row in [
        ['补充费用编辑表', '归属月份', str(period)],
        ['仅录入工资表尚未包含的费用；公司内部已入账成本的转分配请勿作为新增费用重复报送。'],
        ['每张费用单一个唯一单号；同单号相同内容重复上传跳过，修改须保留下载的版本号。'],
        ['分配方式：待分摊、均分、指定金额、指定比例；比例用百分数，合计100。'],
        ['每个分配对象占分摊明细一行，每单最多500个对象、每对象至少0.01元；工号为空表示部门费用，按金额未分完的部分保留在原部门。'],
        ['发生日期可早于归属月份；归属月份以本页选择为准。不同月份请分别上传。'],
        ['删除工作表中的一行不会删除系统记录；作废请打开原费用单填写依据。'],
        ['仅包含当前授权范围内可完整查看的未作废费用单；编号、版本、目录请保留。'],
        ['「科目目录」和「组织目录」由系统生成，仅供核对，无需填写。'],
    ]:
        guide.append(row)
    add_fill_instructions(guide)
    for name, headers in HEADERS.items():
        book.create_sheet(name).append(headers)
    labels = {value: key for key, value in MODES.items()}
    entries = expenses.visible_expenses(user).filter(period=period, voided=False).filter(
        Q(organization__in=orgs) | Q(lines__organization__in=orgs)).distinct().select_related(
        'organization', 'cost_item').prefetch_related('shares__organization', 'shares__employee').order_by('pk')
    for expense in entries:
        book['补充费用'].append([expense.reference, expense.occurred_on.isoformat(), expense.organization.code,
            expense.cost_item.code, expense.amount, labels[expense.allocation_mode], expense.note, expense.version])
        for share in expense.shares.all():
            if share.employee and not share.employee.number:
                raise ValidationError('费用分配人员存在缺工号的档案，请先补齐工号后下载编辑表，避免误读为部门费用。')
            book['分摊明细'].append([expense.reference, share.organization.code,
                share.employee.number if share.employee else '', share.value if expense.allocation_mode != 'equal' else None])
    catalog = book.create_sheet('科目目录')
    catalog.append(['科目编码', '成本大类', '科目名称'])
    for item in m.CostItem.objects.filter(company_borne=True).select_related('category').order_by('code'):
        catalog.append([item.code, item.category.name, item.name])
    directory = book.create_sheet('组织目录')
    directory.append(['部门编码', '部门名称'])
    for org in organizations(user, salary=True):
        directory.append([org.code, org.name])
    for sheet in book:
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(color='FFFFFF', bold=True)
            cell.fill = PatternFill('solid', fgColor='36598D')
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = 23
            for cell in column:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
    mark_columns(book['补充费用'], reference=['版本'], prefilled=['费用单号'])
    mark_columns(book['分摊明细'])
    mark_reference_sheet(catalog)
    mark_reference_sheet(directory)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def read_workbook(upload):
    if upload.size > 5 * 1024 * 1024 or not upload.name.lower().endswith('.xlsx'):
        raise ValidationError('请上传不超过5MB的xlsx费用编辑表。')
    try:
        with ZipFile(upload) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 30 * 1024 * 1024:
                raise ValidationError('工作簿过大，请按批次拆分。')
        upload.seek(0)
        book = load_workbook(upload, read_only=True, data_only=False)
        result = {}
        try:
            for name, headers in HEADERS.items():
                if name not in book.sheetnames:
                    raise ValidationError(f'缺少“{name}”工作表，请使用费用编辑表。')
                sheet = book[name]
                if sheet.max_row > 5001 or sheet.max_column > len(headers):
                    raise ValidationError(f'{name}最多5000条记录，请保留标准列。')
                actual = [cell.value for cell in next(sheet.iter_rows(max_row=1))]
                if actual != headers:
                    raise ValidationError(f'{name}表头不完整，请保留标准表头。')
                rows = []
                for index, values in enumerate(sheet.iter_rows(min_row=2, values_only=True), 2):
                    if not any(value is not None and value != '' for value in values):
                        continue
                    row = {key: value.isoformat()[:10] if isinstance(value, (date, datetime)) else
                        str(value).strip() if value is not None else '' for key, value in zip(headers, values)}
                    row['_row'] = index
                    rows.append(row)
                result[name] = rows
        finally:
            book.close()
    except (BadZipFile, ParseError, KeyError, ValueError, OSError):
        raise ValidationError('无法读取文件，请上传有效的xlsx费用编辑表。')
    if not result['补充费用']:
        raise ValidationError('请填写至少一张费用单。')
    return result


def validate(user, period, raw):
    open_period(period)
    allowed = organizations(user, salary=True)
    orgs = {org.code: org for org in allowed}
    people = {employee.number: employee for employee in m.Employee.objects.filter(number__isnull=False)}
    seen, prepared = set(), []
    for row in raw['补充费用']:
        reference = row['费用单号']
        if not reference or reference in seen:
            raise ValidationError(f'补充费用第{row["_row"]}行：单号为空或重复。')
        seen.add(reference)
        existing = m.Expense.objects.filter(reference=reference).first()
        if existing and not expenses.visible_expenses(user).filter(pk=existing.pk).exists():
            raise PermissionDenied('工作簿包含无权查看的费用单号。')
        org = orgs.get(row['归属部门编码'])
        item = m.CostItem.objects.filter(code=row['科目编码'], company_borne=True).first()
        if not org or not item or row['分配方式'] not in MODES:
            raise ValidationError(f'补充费用第{row["_row"]}行：请核对部门编码、科目编码及分配方式。')
        if existing and (existing.period_id != period.pk or existing.organization_id != org.pk or existing.voided):
            raise ValidationError(f'{reference}已作废或属于其他月份／部门，不可覆盖。')
        payload = dict(reference=reference, occurred_on=row['发生日期'], organization=org.pk,
            cost_item=item.pk, amount=row['费用总额'], allocation_mode=MODES[row['分配方式']],
            note=row['说明'], version=row['版本'] or '0')
        form = expenses.ExpenseForm(payload, allowed=allowed, instance=existing)
        if not form.is_valid():
            raise ValidationError(f'补充费用第{row["_row"]}行：' + '；'.join(str(error) for errors in form.errors.values() for error in errors))
        shares = []
        for detail in raw['分摊明细']:
            if detail['费用单号'] != reference:
                continue
            org = orgs.get(detail['部门编码'])
            employee = people.get(detail['工号']) if detail['工号'] else None
            if not org or detail['工号'] and not employee:
                raise ValidationError(f'分摊明细第{detail["_row"]}行：部门或工号无效。')
            share = expenses.ShareForm({'organization': org.pk, 'employee': employee.pk if employee else '',
                'value': detail['金额或比例']}, allowed=allowed, period=period)
            if not share.is_valid():
                raise ValidationError(f'分摊明细第{detail["_row"]}行：分配对象或金额／比例无效。')
            shares.append(share.cleaned_data)
        allocated = expenses.allocated_rows(form.cleaned_data['allocation_mode'], form.cleaned_data['amount'], shares, period)
        same = False
        candidate = form.instance
        if existing:
            current = m.Expense.objects.get(pk=existing.pk)
            old_rows = [dict(organization=share.organization, employee=share.employee, value=share.value, amount=share.amount)
                for share in current.shares.select_related('employee', 'organization').order_by('pk')]
            same = expenses.snapshot(candidate, allocated) == expenses.snapshot(current, old_rows)
            if not same and current.version != form.cleaned_data['version']:
                raise ValidationError(f'{reference}版本已变化，请重新下载最新编辑表。')
        elif form.cleaned_data['version'] != 0:
            raise ValidationError(f'{reference}不存在；新单据版本请留空或填0。')
        prepared.append(dict(values=form.cleaned_data, shares=shares, pk=existing.pk if existing else None,
            expected_version=existing.version if existing else 0, duplicate=same))
    if any(row['费用单号'] not in seen for row in raw['分摊明细']):
        raise ValidationError('分摊明细中的单号必须在补充费用表中存在。')
    return prepared


@transaction.atomic
def commit(user, batch):
    if batch.owner_id != user.pk or batch.kind != 'expense_upload':
        raise PermissionDenied('只能提交本人预览的费用工作簿。')
    if batch.committed:
        return
    allowed = organizations(user, salary=True)
    list(m.Organization.objects.select_for_update().filter(pk__in=allowed.values('pk')).order_by('pk'))
    period = m.Period.objects.select_for_update().get(pk=batch.metadata['period'])
    prepared = validate(user, period, batch.rows[0])
    versions = {row['values']['reference']: row['expected_version'] for row in prepared}
    if versions != batch.metadata['versions']:
        raise ValidationError('预览后费用已变化，请重新上传核对；本批未写入。')
    for row in prepared:
        if not row['duplicate']:
            expenses.save_expense(user, period, row['values'], row['shares'], pk=row['pk'])
    batch.committed = True
    batch.save(update_fields=['committed'])


@login_required
@require_http_methods(['GET', 'POST'])
def upload(request):
    from .views import context
    allowed = organizations(request.user, salary=True)
    if not allowed.exists():
        raise PermissionDenied('你没有薪酬明细权限。')
    data = context(request, 'costs', salary=True)
    data['orgs'] = data['orgs'].filter(pk__in=allowed)
    data['org_options'] = allowed
    status = 200
    try:
        if not data['period']:
            raise ValidationError('请先选择已建立的月份。')
        if request.GET.get('download') == '1':
            response = HttpResponse(workbook(request.user, data['period'], data['orgs']),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            response['Content-Disposition'] = 'attachment; filename="supplemental-expenses.xlsx"'
            m.Audit.objects.create(user=request.user, action='导出补充费用编辑表', detail={'period': str(data['period'])})
            return response
        if request.method == 'POST':
            if request.POST.get('action') == 'commit':
                batch_id = request.POST.get('batch', '')
                batch = get_object_or_404(m.ImportBatch, pk=int(batch_id) if batch_id.isdigit() else 0,
                    kind='expense_upload', owner=request.user)
                commit(request.user, batch)
                messages.success(request, '补充费用已确认，月度台账已更新。')
                return redirect('/costs/expenses/' + data['query'])
            if 'file' not in request.FILES:
                raise ValidationError('请选择费用编辑表。')
            raw = read_workbook(request.FILES['file'])
            prepared = validate(request.user, data['period'], raw)
            data['batch'] = m.ImportBatch.objects.create(owner=request.user, kind='expense_upload', rows=[raw],
                filename=request.FILES['file'].name[:200], metadata={'period': data['period'].pk,
                    'versions': {row['values']['reference']: row['expected_version'] for row in prepared}})
            data['preview'] = [dict(reference=row['values']['reference'], amount=row['values']['amount'],
                status='重复跳过' if row['duplicate'] else '更新' if row['pk'] else '新增') for row in prepared]
    except ValidationError as exc:
        data['errors'] = exc.messages
        status = 400
    return render(request, 'workforce/expense_upload.html', data, status=status)
