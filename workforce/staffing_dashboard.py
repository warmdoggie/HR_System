from calendar import monthrange
from datetime import date
from urllib.parse import urlencode

from django.db.models import Count, Prefetch, Q, Sum
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from .forms import StaffingSimulationForm
from .models import Assignment, Audit, Plan, RevenueGoal, RevenueTeamAccess, RevenueUnit, StaffingDepartment, StaffingMeasurement, StaffingMember, StaffingRoster, StaffingWorksheet
from .staffing import blank_staffing_worksheet
from .staffing_measurement import measurement_details
from .staffing_approvals import approval_version, approvals_for
from .services import shared_test_data


def departments_for_period(team, period):
    departments = StaffingDepartment.objects.filter(team=team)
    if period:
        return departments.filter(Q(is_active=True) | Q(staffingroster__period=period)).distinct()
    return departments.filter(is_active=True)


UNASSIGNED = '__unassigned__'
MANAGEMENT_GROUPS = ['事业部 / 部门管理', '事业部管理']


def division_catalogue(period, as_of=None):
    from .staffing_people import prior_group_paths
    paths = dict(StaffingRoster.objects.filter(period=period).values_list('department_id', 'first_organization')) if period else {}
    historical = prior_group_paths(period, paths, as_of)
    departments = StaffingDepartment.objects.select_related('team', 'revenue_unit')
    departments = departments.filter(Q(is_active=True) | Q(pk__in=paths))
    departments = [row for row in departments if row.pk in paths or row.directory_confirmed or row.group not in MANAGEMENT_GROUPS]
    if as_of and period:
        future = {record.detail['department'] for record in Audit.objects.filter(action='增加部门/小组', detail__period=period.pk)
                  if record.detail.get('department') and (record.detail.get('effective_on') or timezone.localtime(record.created_at).date().isoformat()) > as_of.isoformat()}
        departments = [row for row in departments if row.pk not in future]
    divisions = {}
    for row in departments:
        before = historical.get(row.pk, {})
        row.reporting_team_name = before.get('team', row.team.name if row.team_id else None)
        known = row.pk in paths or not paths or row.directory_confirmed or (row.revenue_unit_id and row.group)
        divisions[row.pk] = before.get('division', paths.get(row.pk) or row.group or '待确认归属') if known else UNASSIGNED
    return departments, divisions


def division_choices(departments, divisions):
    team_labels = {'义乌 toB': 'B端', '义乌 toC': 'C端'}
    categories = {name: set() for name in divisions.values()}
    for row in departments:
        if row.reporting_team_name:
            categories[divisions[row.pk]].add(team_labels.get(row.reporting_team_name, row.reporting_team_name))
    priorities = ['业务客户事业部', '渠道运营部', '产品项目事业部', '视觉设计事业部', '订单统筹事业部', '渠道运营事业部']
    category_order = ['B端', 'C端', '杭州', '公司/共享', '待确认目录']
    choices = []
    for name, teams in categories.items():
        category = '待确认目录' if name == UNASSIGNED else next(iter(teams)) if len(teams) == 1 else '公司/共享'
        choices.append(dict(value=name, name='待确认目录' if name == UNASSIGNED else name, category=category))
    return sorted(choices, key=lambda item: (
        category_order.index(item['category']) if item['category'] in category_order else 3,
        item['category'], priorities.index(item['value']) if item['value'] in priorities else len(priorities), item['name']))


def dashboard_context(request, data):
    from .personnel import can_register
    from .staffing_people import department_directory
    from .staffing_history import change_rows
    period = data['period']
    today = timezone.localdate()
    day = date.fromisoformat(request.GET['date']) if request.GET.get('date') else (
        min(max(today, period.month), period.month.replace(day=monthrange(period.month.year, period.month.month)[1])) if period else today)
    departments, divisions = division_catalogue(data['period'], as_of=day if request.GET.get('date') else None)
    by_id = {row.pk: row for row in departments}
    department_id = request.GET.get('department')
    if not department_id and data['selected_org']:
        linked = next((row for row in departments if str(row.organization_id) == data['selected_org']), None)
        department_id = str(linked.pk) if linked else None
    if department_id and (not department_id.isdigit() or int(department_id) not in by_id):
        raise Http404
    department = by_id.get(int(department_id)) if department_id else None
    division = request.GET.get('division')
    choices = set(divisions.values())
    if division and division not in choices:
        known = (division == UNASSIGNED or StaffingRoster.objects.filter(first_organization=division).exists()
                 or StaffingDepartment.objects.filter(group=division).exists())
        if not known:
            raise Http404
        division = None
    if not division:
        old_team = request.GET.get('team')
        if old_team:
            if old_team != 'shared' and (not old_team.isdigit() or not RevenueUnit.objects.filter(pk=old_team, is_team=True).exists()):
                raise Http404
            old_team_id = None if old_team == 'shared' else int(old_team)
            if department and department.team_id != old_team_id:
                raise Http404
            legacy_choices = {divisions[row.pk] for row in departments if row.team_id == old_team_id}
        else:
            legacy_choices = choices
        division = divisions[department.pk] if department else (
            '业务客户事业部' if '业务客户事业部' in legacy_choices else next(iter(sorted(legacy_choices - {UNASSIGNED})), UNASSIGNED))
    if department and divisions[department.pk] != division:
        raise Http404
    scoped = [row for row in departments if divisions[row.pk] == division]
    if not scoped:
        raise Http404('该部门尚未建立下属小组或岗位目录。')
    editable_teams = set(RevenueTeamAccess.objects.filter(user=request.user).values_list('team_id', flat=True))
    editable_ids = {row.pk for row in scoped if request.user.is_superuser or row.team_id in editable_teams}
    visible_ids = {row.pk for row in scoped} if shared_test_data(request.user) else editable_ids
    rows = department_rows(StaffingDepartment.objects.filter(pk__in=[row.pk for row in scoped]),
                           data['period'], data['orgs'], roster_allowed=True, roster_department_ids=visible_ids,
                           as_of=day if request.GET.get('date') else None)
    changes = change_rows(request.user, period, day, visible_ids)
    movement_editor = can_register(request.user) and period and not period.closed
    for row in rows:
        if division != UNASSIGNED:
            row['group'] = division
            if row['name'] == division:
                row['name'] = '直属岗位'
        row['can_edit'] = row['id'] in editable_ids and row['date_editable']
        row['approval_editable'] = bool(row['id'] in editable_ids and row['active'] and period and not period.closed)
        row['measurement_editable'] = bool(row['approval_editable'] and not by_id[row['id']].revenue_unit_id)
        row['team_id'] = str(by_id[row['id']].team_id) if by_id[row['id']].team_id else 'shared'
        row['changes'] = changes.get(row['id'], [])
        if movement_editor and row['can_edit']:
            org_id = by_id[row['id']].organization_id
            for person in row['people']:
                query = urlencode(dict(month=str(period), org=org_id or '', member=person['id'],
                                       move_type='transfer', effective_on=day.isoformat()))
                person['movement_url'] = reverse('movements') + '?' + query
    selected = department.pk if department else next((row['id'] for row in rows if row['people']), rows[0]['id'])
    department = by_id[selected]
    directory = department_directory(request.user, data['period'], shared=True, as_of=day)
    directory = [dict(row, division=divisions[row['id']]) for row in directory if row['id'] in divisions]
    for row in directory:
        if row['name'] == row['group']:
            row['name'] = '直属岗位'
    period = data['period']
    team_id = str(department.team_id) if department.team_id else 'shared'
    data.update(staffing_dashboard=dict(departments=rows, selected=selected, directory=directory,
                                       division=division, month=str(period) if period else '', date=day.isoformat()),
        staffing_divisions=division_choices(departments, divisions),
        staffing_division=division, dashboard_period=period, staffing_department=department,
        staffing_team_id=team_id, staffing_departments=scoped,
        staffing_editable=selected in editable_ids,
        staffing_date=day, staffing_today=today, staffing_historical=day < today,
        staffing_directory_editable=request.user.is_superuser or bool(editable_teams),
        staffing_request_editable=bool(editable_ids and period and not period.closed))
    return data


def department_rows(departments, period, organizations, *, roster_allowed=False, roster_department_ids=None, as_of=None):
    from .staffing_history import dated_states
    departments = list(departments.select_related('revenue_unit', 'team'))
    eligible = [row for row in departments if roster_department_ids is None or row.pk in roster_department_ids]
    rosters = {row.department_id: row for row in StaffingRoster.objects.filter(
        department__in=eligible, period=period).prefetch_related(Prefetch(
            'members', queryset=StaffingMember.objects.filter(left_on__isnull=True)))} if period and roster_allowed else {}
    has_roster_data = bool(period and StaffingRoster.objects.filter(period=period).exists())
    dated = dated_states(list(rosters.values()), as_of) if as_of else {}
    historical_ids = {person['id'] for state in dated.values() for person in state['people']}
    historical_people = {member.pk: member for member in StaffingMember.objects.filter(pk__in=historical_ids)}
    worksheets = {row.department_id: row for row in StaffingWorksheet.objects.filter(department__in=departments)}
    measurements = {row.department_id: row for row in StaffingMeasurement.objects.filter(department__in=departments, period=period)} if period else {}
    approvals = approvals_for(departments, period)
    goals = {row.unit_id: row for row in RevenueGoal.objects.filter(period=period)} if period else {}
    allowed = set(organizations.values_list('pk', flat=True))
    organization_ids = {row.revenue_unit.organization_id for row in departments if row.revenue_unit_id} & allowed
    assignments, plans = {}, {}
    if period:
        for row in Assignment.objects.filter(organization_id__in=organization_ids, period=period).values(
                'organization_id', 'position').annotate(
                    actual=Count('pk', filter=Q(at_end=True, in_headcount=True)),
                    unknown=Count('pk', filter=Q(at_end__isnull=True, in_headcount=True))):
            assignments.setdefault(row['organization_id'], {})[row['position']] = row
        for row in Plan.objects.filter(organization_id__in=organization_ids, period=period, approved=True).values(
                'organization_id', 'position').annotate(approved=Sum('headcount')):
            plans.setdefault(row['organization_id'], {})[row['position']] = row['approved']
    rows = []
    for department in departments:
        roster = rosters.get(department.pk)
        worksheet = worksheets.get(department.pk)
        active = bool(period and worksheet and worksheet.start_date <= period.month.replace(
            day=monthrange(period.month.year, period.month.month)[1]) and worksheet.end_date >= period.month)
        form = StaffingSimulationForm(worksheet.inputs, method=worksheet.method) if active else None
        values = form.cleaned_data if form and form.is_valid() else None
        actual = values['on_job'] if values and not has_roster_data else None
        approved = approvals[department.pk].headcount if department.pk in approvals else None
        measurement = measurement_details(blank_staffing_worksheet(department, period).method, {})
        if department.revenue_unit_id:
            goal = goals.get(department.revenue_unit_id)
            measurement = measurement_details('revenue', dict(revenue=goal.value if goal else None,
                per_capita=goal.per_capita_value if goal and goal.per_capita_value and goal.per_capita_value > 0 else None),
                source='目标与标准 · 同月目标')
        elif department.pk in measurements:
            saved = measurements[department.pk]
            measurement = measurement_details(saved.method, saved.inputs, basis=saved.basis,
                version=saved.updated_at.isoformat(), source='本月已保存')
        elif values:
            measurement = measurement_details(worksheet.method, values, basis=worksheet.basis,
                source='旧测算参数（示例）' if worksheet.is_demo else '旧测算参数')
        suggested = measurement['suggested']
        organization_id = department.revenue_unit.organization_id if department.revenue_unit_id else None
        assigned = assignments.get(organization_id, {})
        planned = dict(plans.get(organization_id, {}))
        position_approvals = approvals[department.pk].position_headcounts if department.pk in approvals else {}
        planned.update(position_approvals)
        known_actual = bool(assigned) and not any(row['unknown'] for row in assigned.values())
        if assigned:
            actual = sum(row['actual'] for row in assigned.values()) if known_actual else None
        positions = set(planned) | {name for name, row in assigned.items() if row['actual'] or row['unknown']}
        jobs = [dict(name=name, approved=planned.get(name),
                     actual=assigned.get(name, {}).get('actual', 0)
                     if assigned and not assigned.get(name, {}).get('unknown', 0) else None)
                for name in sorted(positions)]
        if roster:
            state = dated.get(roster.pk) if as_of else None
            positions = state['positions'] if state else roster.positions
            actual = sum(positions.values())
            jobs = [dict(name=name, approved=planned.get(name), actual=positions.get(name, 0))
                    for name in sorted(set(positions) | set(planned))]
            if as_of and state is None:
                actual = None
                jobs = [dict(name=name, approved=count, actual=None) for name, count in sorted(planned.items())]
        elif not jobs and values and not has_roster_data:
            jobs = [dict(name=values['position'], approved=approved, actual=actual)]
        if as_of and not roster:
            actual = None
            jobs = [dict(name=name, approved=count, actual=None) for name, count in sorted(planned.items())]
        people = (dated.get(roster.pk, {}).get('people', []) if as_of else [dict(
            id=member.pk, name=member.name, position=member.position, employee_number=member.employee_number,
            level=member.business_level, salary_grade=member.salary_grade,
            version=member.version) for member in roster.members.all()]) if roster else []
        identities = dict(historical_people)
        if roster:
            identities.update({member.pk: member for member in roster.members.all()})
        people = [dict(person, employee_id=person.get('employee_id') or
                       (identities[person['id']].employee_id if person['id'] in identities else None),
                       identity_masked=person.get('identity_masked',
                           identities[person['id']].identity_masked if person['id'] in identities else '')) for person in people]
        rows.append(dict(id=department.pk, name=department.name,
                         active=department.is_active,
                         group=roster.first_organization if roster and roster.first_organization else department.group,
                         approved=approved, suggested=suggested, actual=actual, jobs=jobs, measurement=measurement,
                         target_unit_id=department.revenue_unit_id,
                         approval_version=approval_version(approvals.get(department.pk), period),
                         approval_basis=approvals[department.pk].basis if department.pk in approvals else '',
                         date_available=not as_of or bool(roster and roster.pk in dated),
                         date_editable=not as_of or not roster or bool(dated.get(roster.pk, {}).get('editable')),
                         roster_date=(dated[roster.pk]['day'].isoformat() if as_of and roster and roster.pk in dated
                                      else roster.as_of.isoformat() if roster else ''),
                         people=people,
                         people_ready=bool(dated.get(roster.pk, {}).get('people_initialized')) if as_of and roster else bool(roster and roster.people_initialized),
                         demo=bool(active and worksheet.is_demo)))
    return rows
