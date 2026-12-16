from collections import Counter, defaultdict
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import models as m
from .employee_profiles import visible_employees
from .personnel import allowed_departments, can_register
from .staffing_history import save_day
from .staffing_people import sync_positions
from .views import context


def previous_month(period):
    return (period.month - timedelta(days=1)).replace(day=1)


def carry_sources(user, period, org):
    if not period or period.closed or period.month > timezone.localdate() or not can_register(user):
        return m.StaffingRoster.objects.none()
    departments = allowed_departments(user).filter(is_active=True)
    if org:
        departments = departments.filter(organization_id=org)
    existing = m.StaffingRoster.objects.filter(period=period).values('department_id')
    return m.StaffingRoster.objects.filter(period__month=previous_month(period), people_initialized=True,
        department__in=departments).exclude(department_id__in=existing)


def identity_keys(person):
    return [(key, person[key]) for key in ('employee_id', 'employee_number', 'identity_hash') if person[key]]


def preview(user, period, org):
    sources = list(carry_sources(user, period, org).select_related('department__team').order_by('department_id'))
    members = list(m.StaffingMember.objects.filter(roster__in=sources, left_on__isnull=True)
                   .select_related('employee').order_by('pk'))
    ids = {p.employee_id for p in members if p.employee_id}
    visible = set(visible_employees(user).filter(pk__in=ids).values_list('pk', flat=True))
    assignments = {(a.period.month, a.employee_id): a for a in m.Assignment.objects.filter(
        period__month__in=[previous_month(period), period.month], employee_id__in=ids).select_related('period')}
    by_roster = defaultdict(list)
    keys, names = Counter(), Counter()
    for row in m.StaffingMember.objects.filter(roster__period=period).values(
            'employee_id', 'employee_number', 'identity_hash', 'name'):
        keys.update(identity_keys(row))
        names[row['name']] += 1
    for p in members:
        employee = p.employee if p.employee_id in visible else None
        values = dict(employee_id=p.employee_id, name=employee.name if employee else p.name,
            employee_number=employee.number if employee and employee.number else p.employee_number,
            identity_hash=employee.identity_hash if employee and employee.identity_hash else p.identity_hash,
            identity_tail=employee.identity_tail if employee and employee.identity_hash else p.identity_tail,
            position=p.position, business_level=p.business_level, salary_grade=p.salary_grade,
            source_department=p.source_department)
        keys.update(identity_keys(values))
        names[values['name']] += 1
        by_roster[p.roster_id].append((p, values))

    groups, fingerprint = [], []
    for source in sources:
        department = source.department
        people, conflicts = [], []
        for p, values in by_roster[source.pk]:
            old = assignments.get((previous_month(period), p.employee_id))
            current = assignments.get((period.month, p.employee_id))
            identifiers = identity_keys(values)
            if (p.employee_id and p.employee_id not in visible
                    or any(keys[key] > 1 for key in identifiers)
                    or not identifiers and names[values['name']] > 1
                    or old and old.at_end is False and p.employee.employment_type != 'outsourced'
                    or current and current.organization_id != department.organization_id):
                conflicts.append(p.name)
            people.append(values)
        groups.append(dict(department=department, people=people, conflicts=conflicts))
        fingerprint.append((source.pk, department.pk, department.name, department.group, department.team_id,
                            department.organization_id, people, conflicts))
    token = salted_hmac('carry-roster', str((user.pk, period.company_id, period.pk, period.month, org,
                                            fingerprint))).hexdigest()
    eligible = [g for g in groups if not g['conflicts']]
    return dict(carry_groups=groups, carry_token=token, eligible_count=len(eligible),
                people_count=sum(len(g['people']) for g in eligible), previous_month=previous_month(period))


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def workspace(request):
    data = context(request, 'organization')
    period, org = data['period'], data['selected_org']
    if not period or not can_register(request.user) or not allowed_departments(request.user).filter(
            organization__in=data['orgs'], is_active=True).exists():
        raise PermissionDenied
    if request.method == 'POST':
        locked = m.Period.objects.select_for_update().filter(
            month__in=[period.month, previous_month(period)]).order_by('pk')
        period = {p.pk: p for p in locked}.get(period.pk)
    if not period or period.closed or period.month > data['today']:
        raise PermissionDenied
    data.update(preview(request.user, period, org), workspace_view='roster', shared_test_data=False)
    if request.method == 'GET':
        return render(request, 'workforce/roster_carry.html', data)
    if not constant_time_compare(data['carry_token'], request.POST.get('token', '')):
        return render(request, 'workforce/roster_carry.html', data | {'changed': True}, status=409)
    selected = set(request.POST.getlist('groups'))
    groups = [g for g in data['carry_groups'] if str(g['department'].pk) in selected and not g['conflicts']]
    if not groups or len(groups) != len(selected):
        return HttpResponseBadRequest('请选择可沿用的业务组。')
    total = 0
    for group in groups:
        department = group['department']
        roster = m.StaffingRoster.objects.create(department=department, period=period,
            as_of=period.month, source=f"沿用 {data['previous_month']:%Y-%m} 花名册",
            first_organization=department.group, people_initialized=True)
        m.StaffingMember.objects.bulk_create([m.StaffingMember(roster=roster, **row) for row in group['people']])
        sync_positions(roster)
        save_day(roster, period.month)
        total += len(group['people'])
        m.Audit.objects.create(user=request.user, action='沿用上月花名册', detail=dict(
            period=period.pk, department=department.pk, roster=roster.pk, effective_on=period.month.isoformat(),
            source_month=data['previous_month'].isoformat(), count=len(group['people'])))
    messages.success(request, f'已生成 {period} 花名册，共 {len(groups)} 个业务组、{total} 人。')
    return redirect(reverse('organization') + data['query'])
