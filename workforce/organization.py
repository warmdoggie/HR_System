from calendar import monthrange
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import models as m
from .employee_profiles import scoped_members, visible_employees
from .hiring import capacity_rows
from .personnel import allowed_departments, can_register, visible_records
from .roster_carry import carry_sources
from .services import organizations
from .staffing_approvals import approval_version, approvals_for
from .staffing_people import department_directory
from .views import context


def group_rows(user, period):
    directory = department_directory(user, period)
    groups = m.StaffingDepartment.objects.filter(pk__in=[d['id'] for d in directory]).in_bulk()
    rows = capacity_rows([groups[d['id']] for d in directory], period)
    for row, entry in zip(rows, directory):
        labels = [entry['team']]
        if entry['group'] and entry['group'] != entry['team']:
            labels.append(entry['group'])
        row['path'] = ' / '.join(labels)
        if row['available'] is None:
            row['over'] = None
    return sorted(rows, key=lambda row: row['path'])


def capacity_totals(rows):
    totals = {}
    for key in ('actual', 'approved', 'reserved', 'available', 'over'):
        values = [row[key] for row in rows if row[key] is not None]
        totals[key] = sum(values) if values else None
    totals['incomplete'] = sum(row['available'] is None for row in rows)
    return totals


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def workspace(request):
    data = context(request, 'organization')
    view = request.GET.get('view', 'roster')
    if view not in ('roster', 'capacity', 'snapshot'):
        return HttpResponseBadRequest('请选择花名册、编制表或月度快照。')
    manager = can_register(request.user)
    if view == 'snapshot' and not manager:
        raise PermissionDenied
    period = data['period']
    today = data['today']
    org = data['selected_org']
    groups = group_rows(request.user, period) if period else []
    scope = [row for row in groups if not org or str(row['department'].organization_id) == org]
    group_ids = [row['department'].pk for row in scope]
    if org and not organizations(request.user).filter(pk=org).exists():
        raise PermissionDenied
    if request.method == 'POST':
        if view != 'snapshot' or not period or not scope:
            raise PermissionDenied
        return confirm_snapshot(request, period, group_ids)

    data.update(workspace_view=view, groups=groups, scope=scope, totals=capacity_totals(scope),
        selected_group=scope[0]['department'] if org and scope else None, shared_test_data=False,
        manager=manager, can_edit=bool(period and not period.closed and period.month <= today),
        can_setup=request.user.is_superuser or request.user.revenueteamaccess_set.exists())
    if period:
        end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
        data.update(last_day=end, roster_day=min(today, end))
        if view == 'roster':
            data['can_carry'] = carry_sources(request.user, period, org).exists()
            members = scoped_members(request.user).filter(roster__period=period, roster__department_id__in=group_ids)
            search = request.GET.get('q', '').strip()[:100]
            status = request.GET.get('status', 'active')
            if status not in ('all', 'active', 'departed', 'pending'):
                status = 'active'
            if status == 'active':
                members = members.filter(left_on__isnull=True)
            elif status == 'departed':
                members = members.filter(left_on__isnull=False)
            elif status == 'pending':
                members = members.filter(employee__isnull=True)
            if search:
                members = members.filter(Q(name__icontains=search) | Q(employee_number__icontains=search)
                    | Q(position__icontains=search))
            page = Paginator(members.order_by('name', 'pk'), 25).get_page(request.GET.get('page'))
            if manager:
                visible = set(visible_employees(request.user).filter(
                    pk__in=[p.employee_id for p in page]).values_list('pk', flat=True))
                for person in page:
                    person.profile_visible = person.employee_id in visible
            data.update(people=page, search=search, status=status)
        elif view == 'capacity':
            approvals = approvals_for(group_ids, period)
            for row in scope:
                row['version'] = approval_version(approvals.get(row['department'].pk), period)
        else:
            data.update(snapshot_preview(request, period, group_ids))
    return render(request, 'workforce/organization.html', data)


def snapshot_preview(request, period, group_ids):
    members = scoped_members(request.user).filter(roster__period=period, roster__department_id__in=group_ids)
    page = Paginator(members.order_by('pk'), 40).get_page(request.GET.get('page'))
    ids = {p.employee_id for p in page if p.employee_id}
    visible = set(visible_employees(request.user).filter(pk__in=ids).values_list('pk', flat=True))
    repeated = set(m.StaffingMember.objects.filter(roster__period=period, employee_id__in=ids)
        .values('employee_id').annotate(n=Count('pk')).filter(n__gt=1).values_list('employee_id', flat=True))
    saved = {a.employee_id: a for a in m.Assignment.objects.filter(period=period, employee_id__in=ids)}
    movements = visible_records(request.user)
    arrivals = dict(movements.filter(period=period, kind='arrival',
        member_id__in=[p.pk for p in page]).values_list('member_id', 'effective_on'))
    previous = (period.month - timedelta(days=1)).replace(day=1)
    prior = dict(m.Assignment.objects.filter(period__month=previous, employee_id__in=ids,
        organization__in=organizations(request.user)).values_list('employee_id', 'at_end'))
    roster_ids = {p.roster_id for p in page}
    tracked = set(m.StaffingRosterDay.objects.filter(roster_id__in=roster_ids)
        .values_list('roster_id', flat=True))
    first_day_members = {person['id'] for people in m.StaffingRosterDay.objects.filter(
        roster__department__in=allowed_departments(request.user), roster__period=period,
        day=period.month, people_initialized=True).values_list('people', flat=True)
        for person in people}
    grades = {}
    for employee, state in movements.filter(employee_id__in=visible,
            period__month__lte=period.month).values_list('employee_id', 'after'):
        grades.setdefault(employee, state.get('job_grade', ''))
    rows = []
    for member in page:
        employee = member.employee_id
        group = member.roster.department
        grade = grades.get(employee) or member.salary_grade
        assignment = saved.get(employee)
        note = ''
        if not employee:
            note = '待关联档案'
        elif employee not in visible or employee in repeated or not group.organization_id:
            note = '请核对人员归属'
        elif assignment:
            same = (assignment.organization_id == group.organization_id and assignment.position == member.position
                    and (not grade or assignment.grade == grade))
            note = '已生成' if same else '归属或岗位职级不一致'
        elif not member.position:
            note = '待补岗位'
        start = prior.get(employee)
        if member.pk in arrivals:
            start = arrivals[member.pk] == period.month
        elif member.pk in first_day_members or (
                member.roster_id not in tracked and member.roster.as_of == period.month and start is None):
            start = True
        end = not member.left_on
        counted = True
        if employee in visible and member.employee.employment_type == 'outsourced':
            start = end = counted = False
        if note == '已生成':
            start, end, counted = assignment.at_start, assignment.at_end, assignment.in_headcount
            grade = assignment.grade
            if start is None or end is None:
                note = '已有快照待补在册状态'
            elif member.left_on and end:
                note = '离职与已有快照不一致'
        rows.append(dict(member=member, start=start, end=end, grade=grade, counted=counted, note=note))
    fingerprint = [(r['member'].pk, r['member'].employee_id, r['member'].version, r['member'].name,
        r['member'].roster.department.organization_id, r['member'].position, r['grade'], r['start'], r['end'],
        r['counted'], r['note']) for r in rows]
    token = salted_hmac('organization-snapshot', str((request.user.pk, period.company_id, period.pk,
        sorted(group_ids), page.number, fingerprint))).hexdigest()
    end_date = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
    return dict(snapshot_rows=rows, snapshot_token=token, people=page, month_ended=timezone.localdate() >= end_date,
        new_count=sum(not row['note'] for row in rows))


@transaction.atomic
def confirm_snapshot(request, period, group_ids):
    period = m.Period.objects.select_for_update().get(pk=period.pk)
    if period.closed:
        raise PermissionDenied
    preview = snapshot_preview(request, period, group_ids)
    if not preview['month_ended']:
        raise PermissionDenied
    if not constant_time_compare(request.POST.get('token', ''), preview['snapshot_token']) or not preview['new_count']:
        return render(request, 'workforce/snapshot_changed.html', context(request, 'organization'), status=409)
    records = []
    for row in preview['snapshot_rows']:
        if row['note']:
            continue
        member = row['member']
        grade = row['grade'] or request.POST.get(f'grade_{member.pk}', '').strip()
        flags = [request.POST.get(f'{key}_{member.pk}') for key in ('start', 'end', 'counted')]
        if not grade or len(grade) > 30 or any(value not in ('0', '1') for value in flags):
            return HttpResponseBadRequest('请核对本页职级、月初月末在册状态和计入编制选项。')
        records.append(m.Assignment(period=period, employee_id=member.employee_id,
            organization_id=member.roster.department.organization_id, position=member.position, grade=grade,
            at_start=flags[0] == '1', at_end=flags[1] == '1', in_headcount=flags[2] == '1'))
    m.Assignment.objects.bulk_create(records)
    m.Audit.objects.create(user=request.user, action='花名册生成月度快照',
        detail=dict(period=period.pk, assignments=[record.pk for record in records]))
    messages.success(request, f'已生成 {len(records)} 份月度人员快照。')
    return redirect(request.get_full_path())
