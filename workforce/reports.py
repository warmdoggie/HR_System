from collections import defaultdict
from calendar import monthrange
from decimal import Decimal

from django.db.models import Count, DateField, F, Q, Sum
from django.db.models.functions import Cast, Coalesce, TruncMonth

from .models import Assignment, Budget, BusinessAllocation, CostLine, Output, Plan
from .services import capacity


ZERO = Decimal('0')


def total(query, field='amount'):
    return query.aggregate(value=Sum(field))['value'] or ZERO


def budget_coverage(plans, assignments, budgets):
    plans = list(plans)
    planned_keys = {(p.organization_id, p.position, p.grade) for p in plans}
    unplanned = [a.organization_id for a in assignments if a.in_headcount and a.at_end is not False
        and (a.organization_id, a.position, a.grade) not in planned_keys]
    approved = {p.pk: p for p in plans if p.approved}
    valid = {b.plan_id for b in budgets if b.plan_id in approved
        and b.headcount_version == approved[b.plan_id].version}
    complete_orgs = {p.organization_id for p in approved.values()}
    complete_orgs.difference_update(p.organization_id for p in approved.values() if p.pk not in valid)
    complete_orgs.difference_update(unplanned)
    return dict(complete_orgs=complete_orgs, unplanned=len(unplanned))


def summary(orgs, period):
    orgs = list(orgs)
    costs = CostLine.objects.filter(organization__in=orgs, period=period)
    assignments = Assignment.objects.filter(organization__in=orgs, period=period)
    plans = Plan.objects.filter(organization__in=orgs, period=period).select_related('organization', 'period')
    plan_rows = [dict(plan=p, **capacity(p)) for p in plans]
    budgets = Budget.objects.filter(plan__in=plans, plan__approved=True, headcount_version=F('plan__version'))
    coverage = budget_coverage(plans, assignments, budgets)
    unplanned = coverage['unplanned']
    budget_complete = bool(orgs) and coverage['complete_orgs'] == {o.pk for o in orgs}
    cost, budget = total(costs), total(budgets)
    output = Output.objects.filter(organization__in=orgs, period=period)
    output_complete = bool(orgs) and output.values('organization').distinct().count() == len(orgs)
    revenue = total(output, 'revenue') if output_complete else None
    roster = list(assignments)
    roster_complete = bool(orgs) and {a.organization_id for a in roster} == {o.pk for o in orgs}
    flags_complete = roster_complete and all(a.at_start is not None and a.at_end is not None for a in roster)
    end_complete = roster_complete and all(a.at_end is not None for a in roster)
    people = sum(a.at_end for a in roster) if end_complete else None
    average = Decimal(sum(a.at_start + a.at_end for a in roster)) / 2 if flags_complete else None
    fte = sum((a.computed_fte for a in roster), ZERO) if roster_complete and all(a.computed_fte is not None for a in roster) else None
    return dict(cost=cost, has_costs=costs.exists(), cost_organizations=costs.values('organization').distinct().count(),
                direct=total(costs.filter(kind='direct')), shared=total(costs.filter(kind='shared')),
                unallocated=total(costs.filter(employee__isnull=True)), budget=budget if budget_complete else None,
                known_budget=budget, budget_complete=budget_complete, revenue=revenue,
                known_revenue=total(output, 'revenue'), output_complete=output_complete,
                people=people, average=average, fte=fte, approved=sum(p['approved'] for p in plan_rows),
                reserved=sum(p['reserved'] for p in plan_rows), available=sum(p['available'] for p in plan_rows),
                over=sum(p['over'] for p in plan_rows) + unplanned, unplanned=unplanned, plan_rows=plan_rows,
                remaining=budget - cost if budget_complete else None,
                budget_rate=cost / budget * 100 if budget_complete and budget else None,
                cost_rate=cost / revenue * 100 if revenue else None,
                per_capita=revenue / average if revenue is not None and average else None,
                per_cost=cost / average if average else None)


def department_rows(orgs, period):
    return [dict(organization=org, **summary([org], period)) for org in orgs]


def period_department_rows(orgs, start, end, *, by_date=False):
    orgs = list(orgs)
    if not orgs:
        return []
    first_month, last_month = start.replace(day=1), end.replace(day=1)
    months = [first_month]
    while months[-1] < last_month:
        month = months[-1]
        months.append(month.replace(year=month.year + (month.month == 12), month=month.month % 12 + 1))

    scope = dict(organization__in=orgs, period__month__range=(first_month, last_month))
    group = ('organization_id', 'period__month')
    cost_group = group
    output_query = Output.objects.filter(**scope)
    cost_query = CostLine.objects.filter(**scope)
    month_weights = dict.fromkeys(months, 1)
    undated = {}
    if by_date:
        full_months = []
        for month in months:
            month_end = month.replace(day=monthrange(month.year, month.month)[1])
            month_weights[month] = (min(end, month_end) - max(start, month)).days + 1
            if start <= month and month_end <= end:
                full_months.append(month)
        restricted = Q(date_in_report__isnull=True) & ~Q(period__month__in=full_months)
        date_scope = Q(date_in_report__range=(start, end)) | Q(date_in_report__isnull=True, period__month__in=full_months)
        output_query = output_query.alias(date_in_report=F('occurred_on'))
        cost_query = CostLine.objects.filter(organization__in=orgs).filter(
            Q(expense__isnull=True, period__month__range=(first_month, last_month)) |
            Q(expense__occurred_on__range=(start, end)),
        ).annotate(report_month=Cast(Coalesce(TruncMonth('expense__occurred_on'), 'period__month'), DateField())).alias(
            date_in_report=Coalesce('expense__occurred_on', 'occurred_on'))
        cost_group = ('organization_id', 'report_month')
        undated = {'营收': set(output_query.filter(restricted).values_list(*group)),
                   '费用': set(cost_query.filter(restricted).values_list(*cost_group))}
        output_query = output_query.filter(date_scope)
        cost_query = cost_query.filter(date_scope)
    revenue = {(org, month): value for org, month, value in
        output_query.values_list(*group).annotate(value=Sum('revenue'))}
    costs = {(org, month): value for org, month, value in
        cost_query.values_list(*cost_group).annotate(value=Sum('amount'))}
    snapshots = Assignment.objects.filter(**scope).values(*group).annotate(
        start_count=Count('pk', filter=Q(at_start=True)), end_count=Count('pk', filter=Q(at_end=True)),
        incomplete=Count('pk', filter=Q(at_start__isnull=True) | Q(at_end__isnull=True)),
    ).filter(incomplete=0)
    averages = {(row['organization_id'], row['period__month']): (Decimal(row['start_count']) + row['end_count']) / 2
        for row in snapshots}

    rows = []
    for org in orgs:
        row = dict(organization=org, missing={}, undated={})
        for field, label, values in (('revenue', '营收', revenue), ('cost', '费用', costs), ('average', '人数', averages)):
            missing = [month.strftime('%Y-%m') for month in months if (org.pk, month) not in values
                and (org.pk, month) not in undated.get(label, ())]
            amounts = [values[org.pk, month] * (month_weights[month] if field == 'average' else 1)
                for month in months if (org.pk, month) in values]
            row[field] = sum(amounts, ZERO) if amounts and (not missing or by_date and field != 'average') else None
            if missing:
                row['missing'][label] = missing
            only_month = [month.strftime('%Y-%m') for month in months if (org.pk, month) in undated.get(label, ())]
            if only_month:
                row['undated'][label] = only_month
        people_weight = row['average']
        weights = sum(month_weights.values())
        row['average'] = people_weight / weights if people_weight is not None else None
        row['per_capita'] = row['revenue'] * weights / people_weight if row['revenue'] is not None and people_weight else None
        row['per_cost'] = row['cost'] * weights / people_weight if row['cost'] is not None and people_weight else None
        rows.append(row)
    return rows


def compare_department_periods(current_rows, previous_rows, *, by_date=False):
    previous_by_org = {row['organization'].pk: row for row in previous_rows}
    for row in current_rows:
        previous = previous_by_org.get(row['organization'].pk, {})
        comparison = {}
        for field in ('revenue', 'cost', 'per_capita', 'per_cost'):
            current_value, previous_value = row[field], previous.get(field)
            change = rate = None
            label = '营收' if field in ('revenue', 'per_capita') else '费用'
            incomplete = by_date and any(label in window.get(notes, {})
                for window in (row, previous) for notes in ('missing', 'undated'))
            if current_value is not None and previous_value is not None and not incomplete:
                # Use the same cent precision as the amounts shown in the report.
                current_value = current_value.quantize(Decimal('.01'))
                previous_value = previous_value.quantize(Decimal('.01'))
                change = current_value - previous_value
                if previous_value > 0:
                    rate = change * 100 / previous_value
            comparison[field] = dict(current=current_value, previous=previous_value, change=change, rate=rate)
        row['comparison'] = comparison
        if by_date:
            row['prior_missing'] = previous.get('missing', {})
            row['prior_undated'] = previous.get('undated', {})


def personnel_budget_comparison(user, orgs, period, version=''):
    from .models import Period, PersonnelBudgetVersion
    from .planning_uploads import saved_budgets

    orgs = list(orgs)
    org_ids = {org.pk for org in orgs}
    year = period.month.year
    latest = [record for record in saved_budgets(user, year, period=period)
              if record.department.organization_id in org_ids]
    versions = list(PersonnelBudgetVersion.objects.filter(year=year,
        department_id__in=[record.department_id for record in latest]).order_by('-pk').values_list('version', flat=True))
    versions = list(dict.fromkeys(versions))
    records = ([record for record in saved_budgets(user, year, version, period=period)
                if record.department.organization_id in org_ids] if version else latest)
    budget_orgs = {record.department.organization_id for record in records}
    missing_budgets = [org.name for org in orgs if org.pk not in budget_orgs]
    annual_budget = (sum((Decimal(row['年度合计']) for record in records for row in record.rows), ZERO)
                     if org_ids and not missing_budgets else None)
    start = period.month.replace(month=1)
    amounts = CostLine.objects.filter(organization_id__in=org_ids,
        period__month__range=(start, period.month)).values('period__month', 'organization_id').annotate(value=Sum('amount'))
    by_month = defaultdict(dict)
    for row in amounts:
        by_month[row['period__month']][row['organization_id']] = row['value']
    established = set(Period.objects.filter(month__range=(start, period.month)).values_list('month', flat=True))
    months, cumulative = [], None
    for number in range(1, period.month.month + 1):
        month = start.replace(month=number)
        values = by_month[month]
        actual = sum(values.values(), ZERO) if values else None
        if actual is not None:
            cumulative = (cumulative if cumulative is not None else ZERO) + actual
        months.append(dict(month=month, actual=actual, cumulative=cumulative,
            rate=cumulative / annual_budget * 100 if annual_budget and cumulative is not None else None,
            organizations=len(values), missing_organizations=len(org_ids - values.keys()),
            established=month in established))
    return dict(year=year, annual_budget=annual_budget, actual=cumulative,
        remaining=annual_budget - cumulative if annual_budget is not None and cumulative is not None else None,
        rate=cumulative / annual_budget * 100 if annual_budget and cumulative is not None else None,
        months=months, missing_months=sum(bool(row['missing_organizations']) for row in months),
        missing_budgets=missing_budgets, organization_count=len(org_ids), versions=versions, selected_version=version)


def personnel_cost_charts(orgs, period, comparison):
    items = CostLine.objects.filter(organization__in=orgs, period=period).values('item').annotate(
        amount=Sum('amount')).order_by('-amount', 'item')
    return dict(organization_count=comparison['organization_count'], items=list(items),
        months=[dict(month=row['month'].strftime('%Y-%m'), actual=row['actual'],
            cumulative=row['cumulative'] if row['actual'] is not None else None,
            organizations=row['organizations'], missing_organizations=row['missing_organizations'])
            for row in comparison['months']])


def business_rows(orgs, period):
    assignments = Assignment.objects.filter(organization__in=orgs, period=period)
    costs = CostLine.objects.filter(organization__in=orgs, period=period)
    people_cost = {(r['organization_id'], r['employee_id']): r['value'] for r in costs.filter(employee__isnull=False).values('organization_id', 'employee_id').annotate(value=Sum('amount'))}
    groups = defaultdict(lambda: dict(cost=ZERO, people=set(), fte=ZERO, fte_complete=True, revenue=None, details=[]))
    pending = total(costs.filter(employee__isnull=True))
    assigned_people = set()
    org_names = {o.pk: o.name for o in orgs}
    for assignment in assignments:
        allocations = list(BusinessAllocation.objects.filter(assignment=assignment).order_by('pk'))
        cost = people_cost.pop((assignment.organization_id, assignment.employee_id), ZERO)
        if sum((a.ratio for a in allocations), ZERO) != 1:
            pending += cost
            continue
        allocated = ZERO
        for index, allocation in enumerate(allocations):
            amount = cost - allocated if index == len(allocations) - 1 else (cost * allocation.ratio).quantize(Decimal('.01'))
            allocated += amount
            row = groups[(assignment.organization_id, allocation.business)]
            row['cost'] += amount
            row['people'].add(assignment.employee_id)
            row['details'].append(dict(employee=assignment.employee, organization=org_names[assignment.organization_id],
                                       ratio=allocation.ratio, full_cost=cost, allocated_cost=amount))
            if assignment.computed_fte is None:
                row['fte_complete'] = False
            else:
                row['fte'] += assignment.computed_fte * allocation.ratio
        assigned_people.add(assignment.employee_id)
    for output in Output.objects.filter(organization__in=orgs, period=period):
        row = groups[(output.organization_id, output.business)]
        row['revenue'] = (row['revenue'] or ZERO) + output.revenue
    rows = []
    pending += sum(people_cost.values(), ZERO)
    for (org_id, business), row in groups.items():
        rows.append(dict(business=business, organization=org_names[org_id], organization_id=org_id,
                         details=row['details'], cost=row['cost'], people=len(row['people']),
                         fte=row['fte'] if row['fte_complete'] and row['people'] else None, revenue=row['revenue'],
                         rate=row['cost'] / row['revenue'] * 100 if row['revenue'] else None))
    return dict(rows=rows, pending=pending, people=len(assigned_people),
                cost=sum((r['cost'] for r in rows), ZERO) + pending)
