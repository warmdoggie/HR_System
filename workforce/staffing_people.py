from calendar import monthrange
from types import SimpleNamespace

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .models import Audit, Period, RevenueUnit, RevenueTeamAccess, StaffingDepartment, StaffingMember, StaffingRoster
from .revenue import can_edit_team
from .staffing_history import effective_day, member_state, prepare_day, save_day
from .staffing_employees import basic_employee
from .identity import identity_parts, normalize_identity_number
from .services import shared_test_data


class MemberForm(forms.Form):
    period = forms.ModelChoiceField(queryset=Period.objects.all())
    department = forms.ModelChoiceField(queryset=StaffingDepartment.objects.filter(is_active=True))
    name = forms.CharField(max_length=80)
    employee_number = forms.CharField(max_length=40, required=False)
    identity_number = forms.CharField(max_length=18, required=False)
    position = forms.CharField(max_length=80, required=False)
    business_level = forms.ChoiceField(choices=[('', '待补充'), *StaffingMember.LEVELS], required=False)
    salary_grade = forms.CharField(max_length=30, required=False)
    effective_on = forms.DateField(required=False)

    def clean_identity_number(self):
        return normalize_identity_number(self.cleaned_data['identity_number'])

    def clean(self):
        values = super().clean()
        if 'salary_grade' not in self.data:
            values.pop('salary_grade', None)
        return values


class UpdateMemberForm(MemberForm):
    member = forms.IntegerField(min_value=1)
    version = forms.IntegerField(min_value=0)
    change_kind = forms.ChoiceField(choices=[('correction', '资料更正'), ('transfer', '调部门 / 调岗'), ('departure', '离职')])
    reason = forms.CharField(max_length=1000)
    effective_on = forms.DateField()


class DepartmentForm(forms.Form):
    period = forms.ModelChoiceField(queryset=Period.objects.all())
    team = forms.CharField(max_length=20)
    group = forms.CharField(max_length=80)
    name = forms.CharField(max_length=80)
    effective_on = forms.DateField(required=False)


class MemberChanged(ValidationError):
    pass


def require_team(user, team):
    if not (user.is_superuser or team and can_edit_team(user, team)):
        raise PermissionDenied


def prior_group_paths(period, roster_paths, as_of=None):
    if not period:
        return {}
    day = as_of or period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
    changes = Audit.objects.filter(action='调整小组归属', detail__effective_on__gt=day.isoformat()
                                   ).order_by('detail__effective_on', 'pk').values_list('detail', flat=True)
    result = {}
    for change in changes:
        pk = change['department']
        if pk not in result:
            before = change['before']
            division = before['division'] if change['effective_on'][:7] == day.isoformat()[:7] else (
                roster_paths.get(pk) or before['division'])
            result[pk] = dict(division=division, team=before['team_name'])
    return result


def department_directory(user, period=None, *, shared=False, as_of=None, company_wide=False):
    departments = StaffingDepartment.objects.filter(
        Q(is_active=True) | Q(staffingroster__period=period) if period else Q(is_active=True)
    ).distinct().select_related('team').order_by('team_id', 'group', 'pk')
    if not (company_wide or user.is_superuser or shared and shared_test_data(user)):
        departments = departments.filter(team_id__in=RevenueTeamAccess.objects.filter(user=user).values('team_id'))
    paths = dict(StaffingRoster.objects.filter(period=period).values_list('department_id', 'first_organization')) if period else {}
    history = prior_group_paths(period, paths, as_of)
    result = []
    for row in departments:
        if row.pk not in paths and not row.directory_confirmed and row.group in ['事业部 / 部门管理', '事业部管理']:
            continue
        before = history.get(row.pk, {})
        team = before.get('team', row.team.name if row.team_id else None)
        result.append(dict(id=row.pk, name=row.name, group=before.get('division', paths.get(row.pk) or row.group),
                           team=team or '共享支持', team_id=str(row.team_id) if row.team_id else 'shared'))
    return result


def open_period(period):
    period = Period.objects.select_for_update().get(pk=period.pk)
    if period.closed:
        raise ValidationError('该月份已关账，不能调整人员或部门。')
    return period


def editable_roster(department, period, group=None, *, as_of=None):
    today = timezone.localdate()
    end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
    as_of = as_of or min(max(today, period.month), end)
    roster, _ = StaffingRoster.objects.get_or_create(department=department, period=period,
        defaults=dict(as_of=as_of, source='补充登记', first_organization=group or department.group,
                      people_initialized=True))
    if not roster.people_initialized and any(roster.positions.values()):
        raise ValidationError('该部门目前只有汇总人数，请先导入人员明细，再进行补充登记。')
    return roster


def sync_positions(roster):
    positions = {}
    for row in roster.members.filter(left_on__isnull=True).values('position').annotate(count=Count('pk')):
        name = row['position'] or '岗位待确认'
        positions[name] = positions.get(name, 0) + row['count']
    roster.positions = positions
    roster.people_initialized = True
    roster.save(update_fields=['positions', 'people_initialized'])


@transaction.atomic
def save_member(user, values, *, update=False, ledger=None):
    department = values['department']
    require_team(user, department.team)
    period = open_period(values['period'])
    day = effective_day(period, values.get('effective_on'))
    member = None
    if update:
        from .personnel import can_register
        if not can_register(user):
            raise PermissionDenied('人员调整仅限授权的 HR 专员、HRBP 或管理员。')
        member = StaffingMember.objects.select_for_update(of=('self',)).select_related('roster__department__team').filter(pk=values['member']).first()
        if member is None:
            raise ValidationError('人员记录不存在，请刷新页面。')
        require_team(user, member.roster.department.team)
        if member.roster.period_id != period.pk:
            raise ValidationError('不能将人员移到其他月份，请在原月份调整。')
        if member.version != values['version']:
            raise MemberChanged('这条人员资料已被修改，请刷新后再调整。')
        if member.left_on:
            raise ValidationError('该人员已登记离职，不能继续调整在岗资料。')
        assignment_changed = department.pk != member.roster.department_id or values['position'] != member.position
        if not member.employee_id and (values['change_kind'] != 'correction' or assignment_changed):
            raise ValidationError('请先在编制名单核对并关联员工档案，再登记异动。')
        if assignment_changed:
            from .hiring import capacity_rows, position_available
            list(StaffingDepartment.objects.select_for_update().filter(
                pk__in=[member.roster.department_id, department.pk]).order_by('pk'))
            capacity = capacity_rows([department], period)[0]
            if capacity['available'] is None:
                raise ValidationError('调入业务组缺少核定编制或本月花名册，请先核对。')
            if department.pk != member.roster.department_id and capacity['available'] < 1:
                raise ValidationError('调入业务组没有空缺名额，请先办理编制调整。')
            remaining = position_available(SimpleNamespace(department=department, department_id=department.pk,
                                           position=values['position']), period)
            if remaining is not None and remaining < 1:
                raise ValidationError('调入岗位没有可用核定名额，请先核对岗位编制。')
    peers = StaffingMember.objects.filter(roster__period=period)
    if member:
        peers = peers.exclude(pk=member.pk)
    identity_number = values.get('identity_number', '')
    fingerprint = identity_parts(identity_number)[0] if identity_number else member.identity_hash if member else ''
    if update and values['change_kind'] in ['transfer', 'departure']:
        if (values['name'] != member.name or values['employee_number'] != member.employee_number or
                identity_number and fingerprint != member.identity_hash):
            raise ValidationError('人员异动不能同时更换身份资料，请先通过资料更正核对姓名、工号和身份证号。')
        assignment_changed = (department.pk != member.roster.department_id or
                              values['position'] != member.position or values['business_level'] != member.business_level)
        if values['change_kind'] == 'transfer' and not assignment_changed:
            raise ValidationError('请填写调整后的部门、岗位或业务等级。')
        if values['change_kind'] == 'departure' and assignment_changed:
            raise ValidationError('离职登记保留原部门和岗位，不能同时调部门或调岗。')
    if fingerprint and peers.filter(identity_hash=fingerprint).exists():
        raise ValidationError('本月已有相同身份证号的人员，请调整已有登记。')
    if not fingerprint and not (update and member.employee_id and member.name == values['name']) and peers.filter(name=values['name']).exists():
        raise ValidationError('本月已有同名登记，请调整已有人员；同名新员工请补充身份证号区分。')
    if member and member.employee_id and (
            identity_number and member.employee.identity_hash != fingerprint or
            member.name != values['name'] or member.employee_number != values['employee_number']):
        raise ValidationError('姓名、工号和身份资料请在员工档案中维护。')
    roster = editable_roster(department, period, as_of=day)
    old_roster = member.roster if member else None
    prepare_day(roster, day)
    if old_roster and old_roster.pk != roster.pk:
        prepare_day(old_roster, day)
    before = member_state(member) if member else {}
    if member is None:
        member = StaffingMember(roster=roster)
    for field in ['name', 'employee_number', 'position', 'business_level']:
        setattr(member, field, values[field])
    if 'salary_grade' in values:
        member.salary_grade = values['salary_grade']
    member.roster = roster
    if identity_number:
        member.set_identity_number(identity_number)
    if not member.employee_id:
        member.employee, _ = basic_employee(member, user=user)
    if update:
        if values['change_kind'] == 'departure':
            member.left_on = day
        member.version += 1
    member.save()
    sync_positions(roster)
    if old_roster and old_roster.pk != roster.pk:
        sync_positions(old_roster)
        save_day(old_roster, day)
    save_day(roster, day)
    audit = Audit.objects.create(user=user, action='调整编制人员' if update else '补充人员登记', detail=dict(
        member=member.pk, period=period.pk, effective_on=day.isoformat(),
        change_kind=values['change_kind'] if update else '', reason=values['reason'] if update else '',
        actor_name=user.get_full_name() or user.username, before=before, after=member_state(member)))
    if update and (ledger or values['change_kind'] in ['transfer', 'departure']):
        from .personnel import record_movement
        record_movement(user, member, values['change_kind'], day, before, member_state(member),
                        f'audit-{audit.pk}', values['reason'], ledger)
    return member


@transaction.atomic
def add_department(user, values):
    team_id = values['team']
    if team_id != 'shared' and not team_id.isdigit():
        raise ValidationError('请选择有效团队。')
    team = None if team_id == 'shared' else RevenueUnit.objects.filter(pk=team_id, is_team=True).first()
    if team_id != 'shared' and team is None:
        raise ValidationError('团队不存在。')
    require_team(user, team)
    period = open_period(values['period'])
    day = effective_day(period, values.get('effective_on'))
    if StaffingDepartment.objects.filter(team=team, name=values['name']).exists():
        raise ValidationError('该团队已有同名部门/小组，请选择现有记录。')
    department = StaffingDepartment.objects.create(team=team, group=values['group'], name=values['name'])
    roster = editable_roster(department, period, as_of=day)
    save_day(roster, day)
    Audit.objects.create(user=user, action='增加部门/小组', detail=dict(department=department.pk,
        team=team.pk if team else None, group=department.group, name=department.name, period=period.pk,
        effective_on=day.isoformat(), actor_name=user.get_full_name() or user.username))
    return department
