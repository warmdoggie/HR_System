from decimal import Decimal
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .accounts import application_for
from .models import (Employee, PersonnelMovement, RevenueTeamAccess, StaffingDepartment, StaffingMember)
from .services import organizations
from .staffing_history import effective_day, member_state
from .staffing_people import MemberChanged, open_period, require_team, save_member


def allowed_departments(user):
    rows = StaffingDepartment.objects.select_related('team', 'organization')
    if not user.is_superuser:
        rows = rows.filter(team_id__in=RevenueTeamAccess.objects.filter(user=user).values('team_id'))
    return rows


def can_register(user):
    profile = application_for(user)
    return user.is_superuser or bool(profile and profile.status == 'approved' and
        profile.approved_role in ['hr', 'hrbp'] and user.has_perm('workforce.access_workspace'))


def can_read_salary(user, departments):
    ids = {d.organization_id for d in departments if d}
    return bool(ids) and None not in ids and ids <= set(organizations(user, salary=True).values_list('pk', flat=True))


def latest_movement(member):
    scope = Q(member=member)
    if member.employee_id:
        scope |= Q(employee_id=member.employee_id) | Q(member__employee_id=member.employee_id)
    return PersonnelMovement.objects.filter(scope).first()


def current_terms(member):
    return movement_terms(latest_movement(member))


def movement_terms(latest):
    return dict(last_event=latest.pk if latest else 0,
        previous_status=latest.after.get('employment_status', '') if latest else '',
        previous_grade=latest.after.get('job_grade', '') if latest else '',
        old_salary=latest.new_salary if latest else None)


def lock_history(member, day):
    if member.employee_id:
        Employee.objects.select_for_update().get(pk=member.employee_id)
        if StaffingMember.objects.filter(employee_id=member.employee_id,
                roster__period__month__gt=member.roster.period.month).exists():
            raise ValidationError('该员工已有后续月份花名册，请通过历史调整核对，不能直接修改早期人员资料。')
    latest = latest_movement(member)
    if latest and day < latest.effective_on:
        raise ValidationError('已有更晚的异动记录，不能倒序修改历史。')
    return latest


def record_movement(user, member, kind, day, before, after, source_key, reason='', terms=None):
    lock_history(member, day)
    previous = dict(previous_status='', previous_grade='', old_salary=None) if kind == 'arrival' else current_terms(member)
    terms = terms or {}
    before = dict(before)
    after = dict(after)
    old_status = terms.get('previous_status', previous['previous_status'])
    old_grade = terms.get('previous_grade', previous['previous_grade'])
    old_salary = terms.get('old_salary', previous['old_salary'])
    if before:
        before.update(employment_status=old_status, job_grade=old_grade)
    after.update(employment_status='left' if kind == 'departure' else 'regular' if kind == 'regularization'
                 else old_status, job_grade=terms.get('job_grade', old_grade))
    return PersonnelMovement.objects.create(period=member.roster.period, member=member, employee=member.employee,
        kind=kind, effective_on=day, from_department_id=before.get('department'),
        to_department_id=None if kind == 'departure' else after.get('department'), before=before, after=after,
        old_salary=None if kind == 'arrival' else old_salary,
        new_salary=None if kind == 'departure' else terms.get('new_salary', old_salary),
        source_key=source_key, reason=reason, created_by=user)


class MovementForm(forms.Form):
    member = forms.IntegerField(widget=forms.HiddenInput)
    version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    last_event = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    kind = forms.ChoiceField(label='异动类型', choices=PersonnelMovement.KINDS[1:])
    effective_on = forms.DateField(label='生效日期', widget=forms.DateInput(attrs={'type': 'date'}))
    previous_status = forms.ChoiceField(label='原人员状态', choices=PersonnelMovement.STATUSES[:-1], required=False)
    previous_grade = forms.CharField(label='原职级', max_length=30, required=False)
    old_salary = forms.DecimalField(label='原月薪（元）', max_digits=12, decimal_places=2, min_value=Decimal('0'), required=False)
    department = forms.ModelChoiceField(label='新业务组', queryset=StaffingDepartment.objects.none())
    position = forms.CharField(label='新岗位', max_length=80)
    job_grade = forms.CharField(label='新职级', max_length=30, required=False)
    business_level = forms.ChoiceField(label='新业务等级', choices=[('', '待补充'), *StaffingMember.LEVELS], required=False)
    new_salary = forms.DecimalField(label='新月薪（元）', max_digits=12, decimal_places=2, min_value=Decimal('0'), required=False)
    reason = forms.CharField(label='原因及批准依据', max_length=1000, widget=forms.Textarea(attrs={'rows': 3}))

    def __init__(self, *args, departments, salary, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = departments.filter(is_active=True)
        if self.data.get('kind', self.initial.get('kind')) in {'transfer', 'departure'}:
            self.fields['position'].required = False
        if not salary:
            for name in ['old_salary', 'new_salary']:
                self.fields[name].disabled = True
                self.fields[name].widget = forms.HiddenInput()
                self.initial.pop(name, None)

    def clean_business_level(self):
        if self.data.get('kind') != 'transfer' or 'business_level' not in self.data:
            return self.initial['business_level']
        return self.cleaned_data['business_level']

    def clean(self):
        values = super().clean()
        kind = values.get('kind')
        if kind == 'regularization' and values.get('previous_status') != 'probation':
            self.add_error('previous_status', '转正前必须核对为试用状态。')
        if kind == 'salary' and (values.get('old_salary') is None or values.get('new_salary') is None
                                or values['old_salary'] == values['new_salary']):
            self.add_error('new_salary', '调薪须填写不同的原月薪和新月薪。')
        if kind == 'promotion' and (not values.get('previous_grade') or not values.get('job_grade')
                                   or values['previous_grade'] == values['job_grade']):
            self.add_error('job_grade', '晋升须填写不同的原职级和新职级。')
        return values


@transaction.atomic
def register_movement(user, member, values):
    if not can_register(user):
        raise PermissionDenied('人事异动登记仅限授权的 HR 专员、HRBP 或管理员。')
    period = open_period(member.roster.period)
    member = StaffingMember.objects.select_for_update(of=('self',)).select_related(
        'roster__department__team', 'roster__department__organization', 'employee').get(pk=member.pk)
    require_team(user, member.roster.department.team)
    target = values['department']
    require_team(user, target.team)
    if not member.employee_id:
        raise ValidationError('请先在编制名单核对并关联员工档案，再登记异动。')
    day = effective_day(period, values['effective_on'])
    assignment_changed = target.pk != member.roster.department_id or values['position'] != member.position
    if assignment_changed:
        list(StaffingDepartment.objects.select_for_update().filter(
            pk__in=[member.roster.department_id, target.pk]).order_by('pk'))
    latest = lock_history(member, day)
    if member.version != values['version'] or (latest.pk if latest else 0) != values['last_event']:
        raise MemberChanged('人员资料或异动流水已更新，请重新选择人员后登记。')
    if member.left_on or latest and latest.kind == 'departure':
        raise ValidationError('该人员已离职，不能继续办理在职异动。')
    related = [latest.from_department, latest.to_department] if latest else []
    salary = can_read_salary(user, [member.roster.department, target, *related])
    if not salary and (values['kind'] == 'salary' or values.get('old_salary') is not None or values.get('new_salary') is not None):
        raise PermissionDenied('记录月薪需要原、新组织的薪酬明细权限。')
    terms = movement_terms(latest)
    for key in ['previous_status', 'previous_grade', 'old_salary']:
        if key == 'old_salary' and not salary:
            continue
        if terms[key] not in ('', None) and terms[key] != values[key]:
            raise MemberChanged('原状态、职级或月薪与最近一次异动不一致，请重新核对。')
    if not salary:
        values = dict(values, old_salary=terms['old_salary'], new_salary=terms['old_salary'])
    kind = values['kind']
    if kind != 'departure' and values['old_salary'] is not None and values['new_salary'] is None:
        raise ValidationError('已有原月薪时请填写新月薪；薪酬不变请填写原金额。')
    grade_changed = values['job_grade'] != values['previous_grade']
    if kind in ['regularization', 'salary', 'departure'] and (assignment_changed or grade_changed):
        raise ValidationError('本次类型不能同时调整组织、岗位或职级；请使用调岗或晋升。')
    level = values.get('business_level', member.business_level)
    if kind == 'transfer' and not assignment_changed and level == member.business_level:
        raise ValidationError('调岗须变更部门、岗位或业务等级。')
    payload = dict(period=period, department=target, member=member.pk, version=member.version,
        name=member.name, employee_number=member.employee_number, position=values['position'],
        business_level=level, effective_on=day, reason=values['reason'], change_kind=kind)
    return save_member(user, payload, update=True, ledger=values)


def visible_records(user):
    ids = allowed_departments(user).values('pk')
    return PersonnelMovement.objects.filter(
        Q(from_department__isnull=True) | Q(from_department_id__in=ids),
        Q(to_department__isnull=True) | Q(to_department_id__in=ids)).select_related(
            'from_department__organization', 'to_department__organization', 'created_by', 'member')


def display_record(user, row):
    salary = can_read_salary(user, [row.from_department, row.to_department])
    statuses = dict(PersonnelMovement.STATUSES)
    return dict(id=row.pk, kind=row.get_kind_display(), effective_on=row.effective_on,
        name=row.after.get('name') or row.before.get('name'), number=row.after.get('employee_number') or row.before.get('employee_number'),
        before=row.before, after=row.after, old_status=statuses.get(row.before.get('employment_status', ''), '待核对'),
        new_status=statuses.get(row.after.get('employment_status', ''), '待核对'), salary_visible=salary,
        old_salary=row.old_salary if salary else None, new_salary=row.new_salary if salary else None,
        salary_change=row.salary_change if salary else None, reason=row.reason, source_key=row.source_key,
        actor=row.created_by.get_full_name() or row.created_by.username if row.created_by else '历史记录',
        created_at=row.created_at, identity_pending=not row.employee_id and not row.member.employee_id)


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def workspace(request):
    from .views import context
    data = context(request, 'movements')
    inline = request.headers.get('X-Roster-Editor') == '1'
    data['shared_test_data'] = False
    departments = allowed_departments(request.user)
    rows = visible_records(request.user).filter(period=data['period'])
    if data['selected_org']:
        rows = rows.filter(Q(from_department__organization_id=data['selected_org']) |
                           Q(to_department__organization_id=data['selected_org']))
    query = request.GET.get('q', '').strip()[:100]
    kind = request.GET.get('kind', '')
    if query:
        rows = rows.filter(Q(after__name__icontains=query) | Q(before__name__icontains=query) |
                           Q(after__employee_number__icontains=query) | Q(before__employee_number__icontains=query))
    if kind:
        rows = rows.filter(kind=kind)
    members = StaffingMember.objects.filter(roster__department__in=departments, roster__period=data['period'],
        left_on__isnull=True).select_related('roster__department__team', 'roster__department__organization', 'employee').order_by('name', 'pk')
    if data['selected_org']:
        members = members.filter(roster__department__organization_id=data['selected_org'])
    selected_id = request.POST.get('member') if request.method == 'POST' else request.GET.get('member')
    member = get_object_or_404(members, pk=selected_id) if selected_id and str(selected_id).isdigit() else None
    picker_departments = departments.filter(pk__in=members.values('roster__department_id')).order_by('team__name', 'group', 'name')
    picker_department = request.GET.get('picker_department', str(member.roster.department_id) if member else '')
    form, status = None, 200
    salary_departments = set()
    editable = can_register(request.user)
    if request.method == 'POST' and not editable:
        raise PermissionDenied('仅授权 HR 专员、HRBP 或管理员可登记异动。')
    if request.method == 'POST' and (member is None or request.POST.get('action', 'register') != 'register'):
        return render(request, 'workforce/movements.html', data | {'errors': ['请选择有效人员和登记操作。']}, status=400)
    if member:
        if member.employee_id and editable:
            from .employee_profiles import require_employee_scope
            require_employee_scope(request.user, member.employee)
        salary_orgs = organizations(request.user, salary=True)
        salary_departments = set(departments.filter(organization__in=salary_orgs).values_list('pk', flat=True))
        latest = latest_movement(member)
        related = [latest.from_department, latest.to_department] if latest else []
        salary = member.roster.department_id in salary_departments and (
            not latest or can_read_salary(request.user, related))
        initial = dict(member=member.pk, version=member.version, department=member.roster.department_id,
            position=member.position, business_level=member.business_level, **movement_terms(latest))
        move_type = request.GET.get('move_type')
        if move_type in {'transfer', 'departure'}:
            initial['kind'] = move_type
        if request.GET.get('effective_on'):
            try:
                day = parse_date(request.GET['effective_on'])
                if day is not None:
                    initial['effective_on'] = effective_day(member.roster.period, day)
            except (ValueError, ValidationError):
                pass
        initial.update(job_grade=initial['previous_grade'], new_salary=initial['old_salary'])
        form = MovementForm(request.POST if request.method == 'POST' else None, initial=initial,
                            departments=departments, salary=salary)
        if request.method == 'POST':
            if not salary and (request.POST.get('old_salary') or request.POST.get('new_salary')):
                raise PermissionDenied('你没有该组织的薪酬明细权限。')
            if form.is_valid():
                try:
                    register_movement(request.user, member, form.cleaned_data)
                except ValidationError as exc:
                    form.add_error(None, exc)
                    status = 409 if isinstance(exc, MemberChanged) else 400
                else:
                    messages.success(request, '人事异动已登记，原始流水已保留。')
                    if inline:
                        return JsonResponse({'saved': True})
                    return redirect(reverse('movements') + '?' + urlencode(
                        dict(month=str(data['period']), org=data['selected_org'])))
            else:
                status = 400
    if inline:
        if not editable or not member or not member.employee_id or data['period'].closed:
            raise PermissionDenied
        return render(request, 'workforce/movement_editor.html', dict(selected_member=member,
            form=form, form_salary=salary, salary_departments=sorted(salary_departments)), status=status)
    pagination = Paginator(rows, 30).get_page(request.GET.get('page'))
    records = [display_record(request.user, row) for row in pagination]
    data.update(records=records, pagination=pagination, search=query, selected_kind=kind,
        picker_departments=picker_departments, picker_department=picker_department,
        picker_search=request.GET.get('picker_q', '').strip()[:100],
        movement_kinds=PersonnelMovement.KINDS, members=members, selected_member=member,
        form=form, editable=editable, form_salary=bool(member and salary),
        salary_departments=sorted(salary_departments))
    return render(request, 'workforce/movements.html', data, status=status)
