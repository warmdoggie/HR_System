from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from django.db.models import Count, Q, Sum
from django.urls import reverse

from . import models as m, reports
from .hiring import capacity_rows, applications_in_period, overview_charts as hiring_charts
from .budget_dashboard import build_saved_dashboard
from .planning_uploads import saved_budgets
from .revenue import revenue_target_teams
from .staffing_people import department_directory
from .staffing_approvals import approvals_for
from .services import shared_test_data


def organization_visuals(rows, period):
    teams, departments = {}, {}
    for row in rows:
        department = row['department']
        team = teams.setdefault(department.team_id, dict(
            id=str(department.team_id or 'shared'), name=department.team.name if department.team_id else '共享支持',
            value=0, groups={}))
        group = team['groups'].setdefault(row['group'] or '未分部门', dict(
            name=row['group'] or '未分部门', value=0, children=[]))
        count = row['people'] or 0
        team['value'] += count
        group['value'] += count
        if count:
            group['children'].append(dict(name=department.name, value=count, id=str(department.pk)))
        departments[department.pk] = dict(id=str(department.pk), name=department.name,
            team=team['name'], team_id=team['id'], group=group['name'])
    hierarchy = [dict(id=team['id'], name=team['name'], value=team['value'],
        children=[group for group in team['groups'].values() if group['value']])
        for team in teams.values() if team['value']]
    members = [dict(id=str(member.pk), name=member.name, position=member.position,
                   department=str(member.roster.department_id))
        for member in m.StaffingMember.objects.filter(roster__period=period,
            roster__department_id__in=departments, roster__people_initialized=True,
            left_on__isnull=True).select_related('roster').only('pk', 'name', 'position', 'roster__department_id')]
    total = sum(team['value'] for team in teams.values())
    return dict(hierarchy=hierarchy, departments=list(departments.values()), members=members,
                total=total, unnamed=max(0, total - len(members)))


def cost_waterfall(orgs, period):
    ids = {org.pk for org in orgs}
    before = (period.month - timedelta(days=1)).replace(day=1)
    records = list(m.CostLine.objects.filter(organization_id__in=ids,
        period__month__in=[before, period.month]).values('period__month', 'organization_id', 'item').annotate(value=Sum('amount')))
    if not ids or any({r['organization_id'] for r in records if r['period__month'] == month} != ids
                      for month in [before, period.month]):
        return dict(rows=[], before=before.strftime('%Y-%m'), after=str(period))
    totals, changes = {before: Decimal(0), period.month: Decimal(0)}, {}
    for row in records:
        month = row['period__month']
        totals[month] += row['value']
        changes[row['item']] = changes.get(row['item'], Decimal(0)) + row['value'] * (1 if month == period.month else -1)
    changes = sorted(((label, value) for label, value in changes.items() if value), key=lambda row: abs(row[1]), reverse=True)
    if len(changes) > 5:
        changes = changes[:4] + [('其他科目', sum((value for _, value in changes[4:]), Decimal(0)))]
    running = totals[before]
    bars = [dict(label=before.strftime('%Y-%m'), start=0, end=running, value=running, total=True)]
    for label, value in changes:
        bars.append(dict(label=label, start=running, end=running + value, value=value, total=False))
        running += value
    bars.append(dict(label=str(period), start=0, end=totals[period.month], value=totals[period.month], total=True))
    return dict(rows=bars, before=before.strftime('%Y-%m'), after=str(period))


def overview_charts(operations):
    rows = operations['rows']
    rankings = []
    for field, label, unit in [('people', '人数', '人'), ('cost', '成本', '元'), ('revenue', '收入', '元')]:
        known = sorted((row for row in rows if row[field] is not None), key=lambda row: row[field], reverse=True)
        shown = known[:6]
        low = min([row[field] for row in shown] + [0])
        high = max([row[field] for row in shown] + [0])
        span = high - low or 1
        bars = [dict(row, value=row[field], width=float(abs(row[field]) / span * 100),
                     left=float((min(row[field], 0) - low) / span * 100)) for row in shown]
        rankings.append(dict(key=field, label=label, unit=unit, rows=bars, total=len(known),
                             missing=len(rows) - len(known), zero=float(-low / span * 100)))
    fields = [('people', '在岗人员'), ('approved', '核定编制'),
              ('annual_budget', '年度预算'), ('cost', '实际成本'), ('revenue', '实际收入')]
    coverage = []
    for field, label in fields:
        count = sum(row[field] is not None for row in rows)
        coverage.append(dict(label=label, count=count, percent=count / len(rows) * 100 if rows else 0))
    grouped = {}
    for row in rows:
        grouped.setdefault(row['department'].team_id, []).append(row)
    matrix = []
    for group in grouped.values():
        department = group[0]['department']
        cells = []
        for field, label in fields:
            count = sum(row[field] is not None for row in group)
            cells.append(dict(label=label, count=count, percent=count / len(group) * 100))
        matrix.append(dict(name=department.team.name if department.team_id else '共享支持',
                           total=len(group), cells=cells))
    return dict(rankings=rankings, coverage=coverage,
                matrix=matrix, targets=operations['targets'])


def annual_target_progress(organization_ids, month):
    monthly = m.Output.objects.filter(organization_id__in=organization_ids,
        period__month__range=(date(month.year, 1, 1), month)).values('period_id').annotate(
            amount=Sum('revenue'), organizations=Count('organization_id', distinct=True)).filter(
                organizations=len(organization_ids))
    amounts = [row['amount'] for row in monthly]
    return (sum(amounts, Decimal(0)) if amounts else None, len(amounts))


def overview_data(user, orgs, period, *, filtered=False):
    directory = department_directory(user, period, shared=True)
    departments = m.StaffingDepartment.objects.filter(pk__in=[row['id'] for row in directory]).select_related(
        'team', 'organization', 'revenue_unit')
    if filtered:
        departments = departments.filter(organization__in=orgs)
    departments = list(departments)
    directory_departments = departments
    ids = [row.pk for row in departments]
    applications = list(applications_in_period(user, period).filter(department_id__in=ids))
    hiring_ids = {a.department_id for a in applications}
    goals = {row.unit_id: row for row in m.RevenueGoal.objects.filter(period=period).select_related('period')}
    saved = saved_budgets(user, period.month.year, period=period)
    budgets = {row.department_id: row for row in saved
               if row.department_id in ids}
    budget_dashboard = build_saved_dashboard(list(budgets.values()), period.month.year, directory)
    approvals = approvals_for(departments, period)
    roster_ids = set(m.StaffingRoster.objects.filter(period=period, department_id__in=ids).values_list('department_id', flat=True))
    financial_ids = set(m.Organization.objects.filter(
        Q(costline__period=period) | Q(output__period=period) | Q(plan__period=period)
    ).values_list('pk', flat=True))
    departments = [row for row in departments if row.pk in roster_ids or row.pk in budgets
        or row.pk in approvals and not approvals[row.pk].is_demo
        or row.revenue_unit_id in goals or row.organization_id in financial_ids or row.pk in hiring_ids]
    allowed = {row.pk for row in orgs}
    rows = capacity_rows(departments, period)
    for row in rows:
        department = row['department']
        organization = department.organization
        finance = reports.summary([organization], period) if organization and organization.pk in allowed else None
        goal = goals.get(department.revenue_unit_id)
        record = budgets.get(department.pk)
        row.update(people=row['actual'], organization=organization,
            organization_visible=bool(organization and organization.pk in allowed),
            target=goal.value if goal else None,
            target_start=goal.effective_dates[0] if goal else None,
            target_end=goal.effective_dates[1] if goal else None,
            annual_budget=sum((Decimal(item['年度合计']) for item in record.rows), Decimal(0)) if record else None,
            cost=finance['cost'] if finance and finance['has_costs'] else None,
            budget=finance['budget'] if finance else None,
            revenue=finance['revenue'] if finance else None,
            remaining=finance['remaining'] if finance and finance['has_costs'] else None,
            staffing_url=reverse('staffing_planning') + '?' + urlencode({'month': str(period), 'department': department.pk}),
            budget_url=reverse('budgets') + '?' + urlencode({'month': str(period), 'department': department.pk}),
            cost_url=reverse('costs') + '?' + urlencode({'month': str(period), 'org': organization.pk}) if organization else '')
    known_people = [row['people'] for row in rows if row['people'] is not None]
    known_approvals = [row['approved'] for row in rows if row['approved'] is not None]
    known_budgets = [row['annual_budget'] for row in rows if row['annual_budget'] is not None]
    staffing = dict(people=sum(known_people) if known_people else None,
        approved=sum(known_approvals) if known_approvals else None,
        missing_people=len(rows) - len(known_people), missing_approvals=len(rows) - len(known_approvals),
        reserved=sum(row['reserved'] for row in rows), over=sum(row['over'] for row in rows),
        available=sum(row['available'] for row in rows) if rows and all(row['available'] is not None for row in rows) else None)
    teams = revenue_target_teams()
    if not (user.is_superuser or shared_test_data(user)):
        teams = teams.filter(pk__in=m.RevenueTeamAccess.objects.filter(user=user).values('team_id'))
    targets = []
    if not filtered:
        month = period.month
        month_end = month.replace(day=monthrange(month.year, month.month)[1])
        year_dates = (date(month.year, 1, 1), date(month.year, 12, 31))
        for team in teams:
            goal = goals.get(team.pk)
            start, end = goal.effective_dates if goal else (None, None)
            target = dict(team=team, value=goal.value if goal else None,
                start=start, end=end, annual=(start, end) == year_dates, actual=None,
                annual_actual=None, covered_months=0, monthly_reference=None,
                percent=None, width=0, note='待补充收入')
            team_groups = [d for d in directory_departments if d.team_id == team.pk]
            team_rows = [r for r in rows if r['department'].team_id == team.pk]
            if team_groups and {d.pk for d in team_groups} == {r['department'].pk for r in team_rows} and all(
                    r['revenue'] is not None for r in team_rows):
                target['actual'] = sum({r['organization'].pk: r['revenue'] for r in team_rows}.values(), Decimal(0))
            progress_actual = target['actual']
            if target['annual'] and target['value']:
                target['monthly_reference'] = target['value'] / 12
                organization_ids = {d.organization_id for d in team_groups}
                if organization_ids and organization_ids <= allowed:
                    target['annual_actual'], target['covered_months'] = annual_target_progress(organization_ids, month)
                progress_actual = target['annual_actual']
            if not goal or goal.value is None:
                target['note'] = '待设置目标'
            elif not target['annual'] and (start, end) != (month, month_end):
                target['note'] = '目标期限与本月不同'
            elif goal.value == 0:
                target['note'] = '目标为零，不计算完成率'
            elif progress_actual is not None:
                target['percent'] = progress_actual / goal.value * 100
                target['width'] = max(0, min(100, target['percent']))
                target['note'] = ''
            targets.append(target)
    linked = {row['organization'].pk for row in rows if row['organization']}
    finance_orgs = orgs if filtered else orgs.filter(
        Q(pk__in=linked) | Q(pk__in=financial_ids, staffing_department__isnull=False))
    recruitment = hiring_charts(rows, applications)['arrival']
    hiring = dict(arrival=recruitment, arrivals=sum(a.month_arrived for a in applications),
        pending=sum(a.status == 'pending' for a in applications), ready=sum(a.status == 'ready' for a in applications))
    capacity = sorted((r for r in rows if r['approved'] is not None and r['people'] is not None),
        key=lambda r: (-r['over'], -(r['available'] or 0), r['department'].pk))[:6]
    maximum = max([max(r['approved'], r['people'] + r['reserved']) for r in capacity] + [1])
    capacity = [dict(r, actual_width=r['people'] / maximum * 100,
        held_width=r['reserved'] / maximum * 100, approved_marker=r['approved'] / maximum * 100) for r in capacity]
    total_budget = budget_dashboard['total']
    components = [dict(label=label, value=Decimal(value) / 100, width=value / total_budget * 100 if total_budget else 0)
        for label, value in zip(['工资薪酬', '企业社保公积金', '福利', '招聘'], budget_dashboard['components'])]
    return dict(rows=rows, staffing=staffing, targets=targets, financial_orgs=finance_orgs,
        hiring=hiring, capacity=capacity, budget_components=budget_dashboard['components'], components=components,
        budget_divisions=[dict(name=d['name'], value=Decimal(d['total']) / 100,
            width=d['total'] / total_budget * 100 if total_budget else 0) for d in budget_dashboard['divisions'][:4]],
        annual_budget=sum(known_budgets, Decimal(0)) if known_budgets else None,
        budget_groups=len(known_budgets), missing_budgets=len(rows) - len(known_budgets),
        missing_costs=sum(row['cost'] is None for row in rows),
        missing_revenue=sum(row['revenue'] is None for row in rows),
        linked_organizations=linked)
