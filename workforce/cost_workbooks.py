from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import F, Sum

from .models import Assignment, CostItem, CostLine, PersonalContribution, StaffingMember
from .services import ITEMS


IDENTITY = ['期间', '组织编码', '组织名称', '工号', '姓名']
OCCURRENCE_COLUMN = '发生日期'
PERSONAL = ['个人社保', '个人公积金']
NOTES = ['本表企业成本合计 / 元', '数据来源', '批次号', '备注']
LEGACY_SUMMARIES = ['补充费用汇入 / 元', '合计 / 元']


def template_data(orgs, period):
    social_names = set(CostItem.objects.filter(category__code='2', company_borne=True).values_list('name', flat=True))
    lines = CostLine.objects.filter(organization__in=orgs, period=period, expense__isnull=True).values(
        'organization_id', 'organization__code', 'organization__name',
        'employee_id', 'employee__number', 'employee__name', 'occurred_on', 'item').annotate(amount=Sum('amount')).order_by(
            'organization__code', 'employee__number', 'employee_id', F('occurred_on').asc(nulls_first=True), 'item')
    people, used = {}, set()
    for line in lines:
        day = line['occurred_on']
        key = (line['organization_id'], line['employee_id'], day)
        row = people.setdefault(key, dict(identity=[str(period), line['organization__code'],
            line['organization__name'], line['employee__number'] or '',
            line['employee__name'] or '待分摊到人', day.isoformat() if day else ''], amounts={}))
        name = '单位社保' if line['item'] in social_names else line['item']
        row['amounts'][name] = row['amounts'].get(name, Decimal('0')) + line['amount']
        used.add(name)
    for contribution in PersonalContribution.objects.filter(organization__in=orgs, period=period).select_related(
            'employee', 'organization', 'cost_item'):
        row = people.setdefault((contribution.organization_id, contribution.employee_id, None), dict(identity=[str(period),
            contribution.organization.code, contribution.organization.name, contribution.employee.number or '',
            contribution.employee.name, ''], amounts={}))
        row['amounts'][contribution.cost_item.name] = contribution.amount
    listed_people = {(organization, employee) for organization, employee, day in people}
    for assignment in Assignment.objects.filter(organization__in=orgs, period=period).select_related('employee', 'organization'):
        if (assignment.organization_id, assignment.employee_id) in listed_people:
            continue
        people.setdefault((assignment.organization_id, assignment.employee_id, None), dict(identity=[str(period),
            assignment.organization.code, assignment.organization.name, assignment.employee.number or '',
            assignment.employee.name, ''], amounts={}))
    for member in StaffingMember.objects.filter(roster__department__organization__in=orgs, roster__period=period,
            employee__isnull=False).select_related('employee', 'roster__department__organization'):
        org = member.roster.department.organization
        if (org.pk, member.employee_id) in listed_people:
            continue
        people.setdefault((org.pk, member.employee_id, None), dict(identity=[str(period), org.code, org.name,
            member.employee.number or '', member.employee.name, ''], amounts={}))
    columns = list(ITEMS) + sorted(used.difference(ITEMS)) + PERSONAL
    rows = [row['identity'] + [row['amounts'].get(name) for name in columns] + [
        sum((value for name, value in row['amounts'].items() if name not in PERSONAL), Decimal('0')), '人员成本台账',
        f'COST-{period}', ''] for row in people.values()]
    return IDENTITY + [OCCURRENCE_COLUMN] + columns + NOTES, rows


def is_wide(headers):
    return set(IDENTITY).issubset(headers) and '科目编码' not in headers


def expand_rows(rows, headers):
    by_name = defaultdict(list)
    for item in CostItem.objects.filter(company_borne=True).union(CostItem.objects.filter(code__in=['2-P', '3-P'])):
        by_name[item.name].append(item)
    columns = [name for name in headers if name and name not in IDENTITY + [OCCURRENCE_COLUMN] + NOTES + LEGACY_SUMMARIES]
    if not columns:
        raise ValidationError('请至少保留一个费用科目列。')
    unknown = [name for name in columns if len(by_name[name]) != 1]
    if unknown:
        raise ValidationError('费用列名称不存在或不唯一，请对照科目目录：' + '、'.join(unknown))
    expanded = []
    for row in rows:
        if not any(row.get(name, '') != '' for name in columns):
            if row.get('补充费用汇入 / 元', '') != '':
                expanded.append(dict(row, _summary_only=True))
            continue
        if not row.get('工号') and row.get('姓名') not in ['', None, '待分摊到人']:
            raise ValidationError(f'第{row["_row"]}行员工缺少工号，请先完善员工档案，避免误记为待分摊费用。')
        for name in columns:
            if row.get(name, '') == '':
                continue
            item = by_name[name][0]
            expanded.append(dict(row, **{'科目编码': item.code, '科目名称': item.name,
                '金额': row[name], '是否分摊': '否' if item.category.direct else '是',
                '_key': f'{row["_row"]}:{item.code}', '_wide': True}))
            if len(expanded) > 5000:
                raise ValidationError('每批最多5000条费用科目记录，请按部门拆分导入。')
    return expanded


def row_key(row, fallback=None):
    return row.get('_key', str(row.get('_row', fallback)))
