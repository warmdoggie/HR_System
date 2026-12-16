"""One workbook and one user confirmation for staffing and personnel budgets."""
import io
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from openpyxl import Workbook, load_workbook

from . import models as m, planning_uploads as uploads
from .staffing_people import department_directory
from .workbook_styles import add_fill_instructions, mark_columns, mark_reference_sheet


SHEETS = {'staffing_inputs': '编制测算参数', 'staffing_approved': '核定编制', 'personnel_budget': '人员预算'}


def headers(kind):
    return ['团队', '部门/事业部', '业务组'] + [key for key in uploads.HEADERS[kind]
        if key not in ['组织名称', '业务组编号']] + ['业务组编号']


def workbook_bytes(user, period):
    book = Workbook()
    guide = book.active
    guide.title = '说明'
    for values in [
        ['编制与预算统一导入工作簿'],
        ['编制归档月份', str(period), '预算年度', period.month.year],
        ['填写后上传本工作簿，一次校验、一次确认，分别更新编制测算、核定编制及人员预算图表。'],
        ['不需更新的sheet可清空数据行并保留表头；未填写的预置空行自动跳过。请保留所有标准sheet及列名。'],
        ['各业务表预填团队、部门/事业部、业务组；编号由系统带出，不自行编造或调整组织归属。'],
        ['「目录」由系统生成，仅供核对，无需填写。'],
        ['编制测算参数：仅比例法和工时法，填写完整参数和依据；目标倒推法读取单独导入的经营目标。'],
        ['核定编制：填写已核定的业务组编制数和依据；测算参数不会自动变成核定结果。'],
        ['人员预算：按业务组、岗位和职级填写年度计划；月薪单位元，企业费率用小数，例如0.285。'],
        ['在编人员：按薪酬台账填“在编月实际薪酬合计”；新增名额：填“职级薪酬中位值”；同一预算单元合并计算。'],
        ['新增编制＝编制数－现有在编。年度薪酬＝（在编月实际薪酬合计＋新增编制×职级薪酬中位值）×（1＋企业费率）×12。'],
        ['年度合计再加福利和招聘预算；结果列由系统重算。有在编人员须填实际薪酬合计，有新增名额须填中位值；无对应人数可留空。'],
        ['现有在编超过编制数须先核对；预算不代替实际费用，实际发生费用仍在人工成本模块录入。'],
        ['导入预算时请填写新的预算版本号；经营目标使用独立的经营目标模板，不放入本工作簿。'],
    ]:
        guide.append(values)
    add_fill_instructions(guide)
    directory = {str(row['id']): row for row in department_directory(user, period)}
    for kind, title in SHEETS.items():
        source = load_workbook(io.BytesIO(uploads.workbook_bytes(user, kind, period)))
        try:
            sheet = book.create_sheet(title)
            columns = headers(kind)
            sheet.append(columns)
            source_headers = [cell.value for cell in source['数据'][1]]
            for values in source['数据'].iter_rows(min_row=2, values_only=True):
                row = dict(zip(source_headers, values))
                path = directory[str(row['业务组编号'])]
                row.update({'团队': path['team'], '部门/事业部': path['group'], '业务组': row['组织名称']})
                sheet.append([row.get(key, '') for key in columns])
            sheet.auto_filter.ref = sheet.dimensions
            sheet.freeze_panes = 'D2'
            mark_columns(sheet, reference=[*uploads.DIRECTORY_HEADERS,
                *(uploads.CALCULATED_BUDGET_HEADERS if kind == 'personnel_budget' else [])])
        finally:
            source.close()
    catalog = book.create_sheet('目录')
    catalog.append(['团队', '部门/事业部', '业务组', '业务组编号'])
    for key, row in directory.items():
        catalog.append([row['team'], row['group'], row['name'], key])
    mark_reference_sheet(catalog)
    return uploads.formatted_workbook(book)


def filled(row, kind, defaults):
    if kind == 'staffing_inputs':
        fields = ['业务人数', '支撑比例（%）', '总标准工时', '单人可用工时', '出勤率（%）', '依据']
    elif kind == 'staffing_approved':
        fields = ['核定编制数', '依据']
    else:
        fields = ['岗位名称', '职级', '在编月实际薪酬合计', '职级薪酬中位值']
        if any(row.get(key, '') not in ['', '0', '0.0', '0.00'] for key in ['福利预算', '招聘预算']):
            return True
    if any(row.get(key, '') != '' for key in fields):
        return True
    expected = defaults.get(row.get('业务组编号'), {})
    if kind == 'staffing_inputs':
        return row.get('测算方法', '') not in ['', expected.get('测算方法', '')]
    if kind == 'personnel_budget':
        for key in ['编制数', '现有在编', '社保公积金费率']:
            value = row.get(key, '')
            if value == '':
                continue
            try:
                if Decimal(value) == Decimal(str(expected.get(key, ''))):
                    continue
            except InvalidOperation:
                pass
            return True
    return False


def preview(user, upload, period, version, *, budget_only=False):
    from . import roster_budget
    parts, errors, raw_rows, checked_rows = {}, [], [], []
    measurements = dict(m.StaffingMeasurement.objects.filter(period=period).values_list('department_id', 'method'))
    from .staffing_approvals import approvals_for
    approvals = {pk: row.headcount for pk, row in approvals_for(uploads.departments(user, period).values(), period).items()}
    defaults = {key: {'测算方法': {'ratio': '比例法', 'hours': '工时法'}.get(
        measurements.get(department.pk, department.method), ''),
        '编制数': approvals.get(department.pk, ''), '社保公积金费率': '0.285'}
        for key, department in uploads.departments(user, period).items()}
    for kind, title in SHEETS.items():
        if budget_only and kind != 'personnel_budget':
            continue
        upload.seek(0)
        raw = uploads.read_rows(upload, kind, sheet_name=title, alternative_headers=(
            ['团队', '部门/事业部', '组织名称', '业务组编号', *roster_budget.INPUTS] if budget_only else ()))
        if budget_only and raw and '计划招聘人数' in raw[0]:
            raw = roster_budget.changed_rows(raw, user, period)
        else:
            raw = [row for row in raw if filled(row, kind, defaults)]
        if not raw:
            continue
        metadata, part_errors = uploads.preview_metadata(user, raw, kind, period, version)
        parts[kind] = metadata
        errors.extend(part_errors)
        raw_rows.extend(dict(row, _kind=kind) for row in raw)
        checked_rows.extend(dict(row, _kind=kind) for row in metadata['preview_rows'])
        if len(raw_rows) > 5000:
            raise ValidationError('本工作簿合计最多5000条业务明细，请拆分上传。')
    if not raw_rows:
        if budget_only:
            raise ValidationError('人员预算没有待保存的填写项。请在需要编预算的小组填写薪酬或招聘计划。')
        raise ValidationError('请至少填写一张业务sheet；预置组织信息和空白输入不作为导入记录。')
    ids = sorted({key for metadata in parts.values() for key in metadata['ids']})
    metadata = {'period_id': period.pk, 'version': version, 'year': period.month.year,
                'ids': ids, 'directory': uploads.directory_state(user, 'staffing_budget', period, ids),
                'parts': parts, 'preview_rows': checked_rows,
                'total': parts.get('personnel_budget', {}).get('total', '')}
    return m.ImportBatch.objects.create(owner=user, kind='staffing_budget', filename=upload.name[:200],
                                        rows=raw_rows, metadata=metadata, errors=errors)


def commit(user, batch, period):
    # The caller holds the month and department locks and the enclosing transaction.
    for kind, metadata in batch.metadata['parts'].items():
        if uploads.baseline(kind, period, metadata['ids']) != metadata['baseline']:
            raise ValidationError(f'{SHEETS[kind]}在预览后已变化，请重新上传；整批未写入。')
    for kind, metadata in batch.metadata['parts'].items():
        child = m.ImportBatch.objects.create(owner=user, kind=kind, filename=batch.filename,
            rows=[row for row in batch.rows if row['_kind'] == kind],
            metadata=dict(metadata, parent_batch_id=batch.pk))
        uploads.commit(user, child.pk)
    batch.committed = True
    batch.save(update_fields=['committed'])
    m.Audit.objects.create(user=user, action='确认编制与预算工作簿',
        detail={'batch': batch.pk, 'period': str(period), 'sheets': list(batch.metadata['parts'])})
    return batch
