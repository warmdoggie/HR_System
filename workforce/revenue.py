from decimal import Decimal

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404

from .models import Audit, RevenueGoal, RevenueUnit, RevenueTeamAccess, RevenueRevision, StaffingDepartment


def goal_department_groups(units):
    units = list(units)
    departments = StaffingDepartment.objects.filter(
        organization_id__in=[unit.organization_id for unit in units if unit.organization_id])
    by_org = dict(departments.values_list('organization_id', 'group'))
    by_unit = dict(StaffingDepartment.objects.filter(revenue_unit_id__in=[unit.pk for unit in units])
                   .values_list('revenue_unit_id', 'group'))
    return {unit.pk: by_unit.get(unit.pk) or by_org.get(unit.organization_id, '') for unit in units}


def can_edit_team(user, team):
    return user.is_superuser or RevenueTeamAccess.objects.filter(user=user, team=team).exists()


def snapshot(team, period):
    units = [team, *team.departments.all()] if team.is_team else [team]
    goals = {goal.unit_id: goal for goal in RevenueGoal.objects.filter(unit__in=units, period=period).select_related('period')}
    rows = []
    for unit in units:
        goal = goals.get(unit.pk)
        start, end = (goal or RevenueGoal(period=period)).effective_dates
        rows.append({'unit_id': unit.pk, 'name': unit.name,
                     'value': format(goal.value, '.2f') if goal and goal.value is not None else None,
                     'per_capita_value': format(goal.per_capita_value, '.2f') if goal and goal.per_capita_value is not None else None,
                     'start_date': start.isoformat(), 'end_date': end.isoformat(),
                     'basis': goal.basis if goal else ''})
    return rows


def record_revision(user, team, period, before, action='保存营收目标'):
    # Callers hold the period lock, including for the first version.
    last = RevenueRevision.objects.filter(team=team, period=period).aggregate(last=Max('version'))['last'] or 0
    return RevenueRevision.objects.create(team=team, period=period, version=last + 1,
        user=user, action=action, before=before, after=snapshot(team, period))


def revenue_target_teams():
    goals = RevenueGoal.objects.filter(Q(value__isnull=False) | Q(per_capita_value__isnull=False))
    return RevenueUnit.objects.filter(is_team=True).filter(
        Q(created_in_staffing=False) | Q(pk__in=goals.values('unit_id')) |
        Q(pk__in=RevenueUnit.objects.filter(is_team=False, parent__isnull=False).values('parent_id')))


def target_groups(user, orgs, period, filtered=False):
    goals = {goal.unit_id: goal for goal in RevenueGoal.objects.filter(period=period).select_related('period')} if period else {}
    groups = goal_department_groups(RevenueUnit.objects.filter(is_team=False))
    def entry(unit):
        goal = goals.get(unit.pk)
        start, end = (goal or RevenueGoal(period=period)).effective_dates if period else (None, None)
        return dict(unit=unit, value=goal.value if goal else None, start_date=start, end_date=end,
                    per_capita_value=goal.per_capita_value if goal else None,
                    group=groups.get(unit.pk) or '未分类部门', has_goal=goal is not None)
    teams, unassigned = [], []
    for team in revenue_target_teams().prefetch_related('departments'):
        children = list(team.departments.all())
        visible = children
        team_entry = entry(team)
        children_entries = [entry(child) for child in visible]
        group_order = {name: index for index, name in enumerate(dict.fromkeys(child['group'] for child in children_entries))}
        children_entries.sort(key=lambda child: group_order[child['group']])
        for child in children_entries:
            child['same_dates'] = not child['has_goal'] or (child['start_date'], child['end_date']) == (team_entry['start_date'], team_entry['end_date'])
            child['team_start_date'], child['team_end_date'] = team_entry['start_date'], team_entry['end_date']
        allocated = sum((child['value'] or Decimal('0') for child in children_entries if child['same_dates']), Decimal('0'))
        value = team_entry['value']
        department_total = sum((child['value'] or Decimal('0') for child in children_entries), Decimal('0'))
        teams.append(dict(unit=team, whole=True, can_edit=not filtered and can_edit_team(user, team), value=value, allocated=allocated,
                          per_capita_value=team_entry['per_capita_value'],
                          start_date=team_entry['start_date'], end_date=team_entry['end_date'],
                          gap=value - allocated if value is not None else None,
                          missing=sum(child[field] is None for child in children_entries for field in ['value', 'per_capita_value']),
                          has_department_total=any(child['value'] is not None for child in children_entries),
                          different_dates=sum(not child['same_dates'] for child in children_entries),
                          show_department_targets=team.department_targets_enabled,
                          department_total=department_total,
                          department_gap=value - department_total if value is not None else None,
                          departments=children_entries,
                          unit_ids=','.join(str(unit.pk) for unit in [team, *children])))
    for unit in RevenueUnit.objects.filter(is_team=False, parent=None):
        if user.is_superuser and not filtered:
            unassigned.append(entry(unit))
    return teams, unassigned


def save_values(request, period, units, *, action='保存营收目标', use_saved_dates=False):
    anchor = units[0]
    date_unit = anchor.parent if anchor.parent_id else anchor
    previous = snapshot(date_unit, period)
    existing = RevenueGoal.objects.filter(unit=date_unit, period=period).first()
    start, end = (existing or RevenueGoal(period=period)).effective_dates
    if not use_saved_dates and ('start_date' in request.POST or 'end_date' in request.POST):
        field = forms.DateField(label='目标期限')
        submitted_start = field.clean(request.POST.get('start_date', ''))
        submitted_end = field.clean(request.POST.get('end_date', ''))
        if submitted_start > submitted_end:
            raise ValidationError('结束日期不能早于开始日期。')
        if anchor.parent_id and (submitted_start, submitted_end) != (start, end):
            raise ValidationError('小部门请使用所属大团队的目标期限。')
        start, end = submitted_start, submitted_end
    field = forms.DecimalField(required=False, max_digits=16, decimal_places=2, min_value=0)
    values, per_capita_values = {}, {}
    for unit in units:
        key = f'value_{unit.pk}'
        if key not in request.POST:
            raise ValidationError('填写项已变化，请刷新后重新填写。')
        try:
            values[unit.pk] = field.clean(request.POST[key])
        except ValidationError as exc:
            raise ValidationError(f'{unit.name}：' + '；'.join(exc.messages))
        per_capita_key = f'per_capita_{unit.pk}'
        if not unit.is_team and per_capita_key in request.POST:
            try:
                per_capita_values[unit.pk] = field.clean(request.POST[per_capita_key])
            except ValidationError as exc:
                raise ValidationError(f'{unit.name}人均营收目标：' + '；'.join(exc.messages))
    before = list(RevenueGoal.objects.filter(period=period, unit__in=units).values('unit_id', 'value', 'per_capita_value', 'start_date', 'end_date'))
    for unit in units:
        defaults = {'value': values[unit.pk], 'start_date': start, 'end_date': end}
        if unit.pk in per_capita_values:
            defaults['per_capita_value'] = per_capita_values[unit.pk]
        RevenueGoal.objects.update_or_create(unit=unit, period=period,
            defaults=defaults)
    Audit.objects.create(user=request.user, action=action, detail={
        'period': str(period), 'start_date': str(start), 'end_date': str(end),
        'before': [{key: str(value) if value is not None else None for key, value in row.items()} for row in before],
        'after': {str(k): str(v) for k, v in values.items()},
        'per_capita_after': {str(k): str(v) for k, v in per_capita_values.items()}})
    record_revision(request.user, date_unit, period, previous, action)


def change_revenue(request, data):
    action = request.POST['action']
    teams, unassigned = target_groups(request.user, data['orgs'], data['period'], bool(data['selected_org']))
    if action == 'save_revenue':
        team = get_object_or_404(RevenueUnit, pk=request.POST.get('team'), is_team=True)
        if not any(row['unit'] == team and row['can_edit'] for row in teams):
            raise PermissionDenied
        scope = request.POST.get('scope', '')
        if scope == 'team':
            save_values(request, data['period'], [team], action='保存整体营收目标')
            return
        if scope not in ['', 'departments']:
            raise ValidationError('保存类型无效，请刷新页面后重试。')
        units = [team, *team.departments.all()]
        if request.POST.get('unit_ids') != ','.join(str(unit.pk) for unit in units):
            raise ValidationError('部门列表已变化，请刷新页面后重新填写。')
        if scope == 'departments':
            if not team.department_targets_enabled or len(units) == 1:
                raise ValidationError('该团队尚无可保存的部门目标。')
            save_values(request, data['period'], units[1:], action='保存部门营收目标', use_saved_dates=True)
        else:
            save_values(request, data['period'], units)
    elif action == 'save_revenue_department':
        unit = get_object_or_404(RevenueUnit, pk=request.POST.get('unit'), is_team=False)
        permitted = can_edit_team(request.user, unit.parent) if unit.parent_id else request.user.is_superuser
        if not permitted:
            raise PermissionDenied
        save_values(request, data['period'], [unit])
    elif action in ['add_revenue_department', 'assign_revenue_department']:
        team = get_object_or_404(RevenueUnit, pk=request.POST.get('team'), is_team=True)
        if not can_edit_team(request.user, team) or data['selected_org']:
            raise PermissionDenied
        if action == 'add_revenue_department':
            team = RevenueUnit.objects.select_for_update().get(pk=team.pk)
        previous = snapshot(team, data['period'])
        if action == 'add_revenue_department':
            unit = RevenueUnit(name=request.POST.get('name', '').strip(), parent=team)
        else:
            if not request.user.is_superuser:
                raise PermissionDenied
            unit = get_object_or_404(RevenueUnit, pk=request.POST.get('unit'), is_team=False, parent=None)
            unit.parent = team
        unit.full_clean()
        unit.save()
        from .models import StaffingDepartment
        StaffingDepartment.objects.update_or_create(revenue_unit=unit,
            defaults={'team': team, 'name': unit.name, 'method': 'revenue'})
        if action == 'add_revenue_department' and not team.department_targets_enabled:
            team.department_targets_enabled = True
            team.save(update_fields=['department_targets_enabled'])
        label = '添加部门' if action == 'add_revenue_department' else '维护营收目标部门'
        Audit.objects.create(user=request.user, action=label, detail={'unit': unit.pk, 'team': team.pk})
        record_revision(request.user, team, data['period'], previous, label)
    else:
        raise ValidationError('不支持的操作。')
