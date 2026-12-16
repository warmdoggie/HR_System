from copy import copy
from urllib.parse import urlencode

from django import forms
from django.core import signing
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, OuterRef, Prefetch, Q, Subquery, Value
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .identity import identity_parts, normalize_identity_number
from .company_scope import current_company_id
from .models import Assignment, Audit, Employee, Period, StaffingMember
from .personnel import allowed_departments, can_register, current_terms
from .services import organizations
from .staffing_people import MemberChanged
from .staffing_history import prepare_day, save_day


PROFILE_GROUPS = [
    ('基本身份', ['name', 'number', 'identity_number', 'birth_date', 'gender']),
    ('联系方式', ['phone', 'email', 'work_email', 'address']),
    ('任职信息', ['employment_type', 'hire_date', 'employer']),
    ('合同信息', ['contract_type', 'contract_start', 'contract_end', 'probation_end']),
    ('教育信息', ['education', 'school', 'major', 'graduation_date']),
    ('紧急联系人', ['emergency_name', 'emergency_relationship', 'emergency_phone', 'notes']),
]
PROFILE_FIELDS = [name for _, names in PROFILE_GROUPS for name in names if name != 'identity_number']


class ProfileForm(forms.ModelForm):
    baseline = forms.CharField(required=False, widget=forms.HiddenInput)
    identity_number = forms.CharField(label='身份证号', max_length=18, required=False,
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), help_text='已有号码留空保留，仅显示尾号。')
    version = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    member_version = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)

    class Meta:
        model = Employee
        fields = PROFILE_FIELDS
        widgets = {name: forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')
                   for name in ['birth_date', 'hire_date', 'contract_start', 'contract_end', 'probation_end', 'graduation_date']}
        widgets['notes'] = forms.Textarea(attrs={'rows': 2})

    def clean_identity_number(self):
        return normalize_identity_number(self.cleaned_data['identity_number'])

    def clean_number(self):
        return self.cleaned_data['number'] or None

    def clean(self):
        data = super().clean()
        start, end = data.get('contract_start'), data.get('contract_end')
        if start and end and end < start:
            self.add_error('contract_end', '到期日期不能早于开始日期。')
        if data.get('contract_type') == 'indefinite' and end:
            self.add_error('contract_end', '无固定期限合同不填写到期日期。')
        if data.get('birth_date') and data['birth_date'] > timezone.localdate():
            self.add_error('birth_date', '出生日期不能晚于今天。')
        if data.get('hire_date') and data.get('birth_date') and data['hire_date'] < data['birth_date']:
            self.add_error('hire_date', '入职日期不能早于出生日期。')
        if data.get('probation_end') and data.get('hire_date') and data['probation_end'] < data['hire_date']:
            self.add_error('probation_end', '试用期截止日期不能早于入职日期。')
        return data


def profile_values(employee):
    return {field: str(getattr(employee, field) or '') for field in PROFILE_FIELDS}


def profile_token(user, employee, values, purpose='baseline'):
    return signing.dumps(dict(user=user.pk, company=current_company_id(), employee=employee.pk, values=values),
        salt=f'employee-profile-{purpose}', compress=True)


def read_profile_token(token, user, employee, purpose='baseline'):
    try:
        data = signing.loads(token, salt=f'employee-profile-{purpose}')
    except signing.BadSignature:
        raise ValidationError('资料校验信息已失效，请重新打开档案。')
    if (data['user'], data['company'], data['employee']) != (user.pk, current_company_id(), employee.pk):
        raise ValidationError('资料校验信息不属于当前人员或公司，请重新打开档案。')
    return data['values']


def profile_changes(employee, baseline, proposed):
    current = profile_values(employee)
    changes = []
    for field, incoming in proposed.items():
        if incoming == baseline[field] or incoming == current[field]:
            continue
        model_field = Employee._meta.get_field(field)
        labels = dict(model_field.choices or [])
        changes.append(dict(field=field, label=str(model_field.verbose_name), before=baseline[field],
            current=current[field], incoming=incoming, conflict=current[field] != baseline[field],
            before_label=labels.get(baseline[field], baseline[field]) or '空白',
            current_label=labels.get(current[field], current[field]) or '空白',
            incoming_label=labels.get(incoming, incoming) or '清空'))
    return changes


class ProfileConflict(MemberChanged):
    def __init__(self, changes):
        self.changes = changes
        super().__init__('这些字段已被其他人修改，请逐项选择后再保存。')


def merge_profile(employee, baseline, proposed, reviewed, choices):
    changes = profile_changes(employee, baseline, proposed)
    merged = profile_values(employee)
    unresolved = []
    for change in changes:
        field = change['field']
        if change['conflict']:
            if reviewed.get(field) != change['current'] or choices.get(field) not in ('current', 'incoming'):
                unresolved.append(change)
                continue
            if choices[field] == 'current':
                continue
        merged[field] = change['incoming']
    if unresolved:
        raise ProfileConflict([change for change in changes if change['conflict']])
    return merged


def require_hr(user):
    if not can_register(user):
        raise PermissionDenied('员工档案仅限授权 HR、HRBP 和管理员维护。')


def scoped_members(user):
    return StaffingMember.objects.filter(roster__department__in=allowed_departments(user)).select_related(
        'employee', 'roster__period', 'roster__department__organization', 'roster__department__team')


def current_members(employee):
    rows = employee.staffing_members.select_related('roster__period', 'roster__department__organization').order_by('-roster__period__month', '-pk')
    latest = rows.first()
    return list(rows.filter(roster__period=latest.roster.period)) if latest else []


def require_employee_scope(user, employee, member=None, fingerprint=''):
    if user.is_superuser:
        return
    current = current_members(employee)
    latest = Assignment.objects.filter(employee=employee).select_related('period').order_by('-period__month').first()
    if latest and (not current or latest.period.month > current[0].roster.period.month):
        if not organizations(user).filter(pk=latest.organization_id).exists():
            raise Http404
        return
    if current:
        allowed = set(allowed_departments(user).values_list('pk', flat=True))
        if any(row.roster.department_id not in allowed for row in current):
            raise Http404
        return
    if member is None or not (fingerprint or member.identity_hash) or (fingerprint or member.identity_hash) != employee.identity_hash or member.name != employee.name:
        raise Http404


def visible_employees(user):
    if user.is_superuser:
        return Employee.objects.all()
    latest_month = StaffingMember.objects.filter(employee_id=OuterRef('employee_id')).order_by('-roster__period__month').values('roster__period__month')[:1]
    current = StaffingMember.objects.filter(employee__isnull=False).annotate(latest_month=Subquery(latest_month)).filter(roster__period__month=F('latest_month'))
    allowed = allowed_departments(user)
    ids = current.filter(roster__department__in=allowed).values('employee_id')
    denied = current.exclude(roster__department__in=allowed).values('employee_id')
    assignment = Assignment.objects.filter(employee_id=OuterRef('pk')).order_by('-period__month')
    roster = StaffingMember.objects.filter(employee_id=OuterRef('pk')).order_by('-roster__period__month')
    employees = Employee.objects.annotate(member_month=Subquery(roster.values('roster__period__month')[:1]),
        assignment_month=Subquery(assignment.values('period__month')[:1]),
        assignment_org=Subquery(assignment.values('organization_id')[:1]))
    roster_current = Q(assignment_month__isnull=True) | Q(member_month__gte=F('assignment_month'))
    assignment_current = Q(member_month__isnull=True) | Q(assignment_month__gt=F('member_month'))
    return employees.filter((roster_current & Q(pk__in=ids) & ~Q(pk__in=denied)) |
        (assignment_current & Q(assignment_org__in=organizations(user))))


def resolve_employee(user, member, raw_identity=''):
    fingerprint = identity_parts(raw_identity)[0] if raw_identity else member.identity_hash
    if member.employee_id:
        employee = member.employee
    else:
        employee = Employee.objects.filter(identity_hash=fingerprint).first() if fingerprint else None
        if employee and employee.name != member.name:
            raise ValidationError('身份资料与已有档案不一致，请核对姓名和身份证号。')
    if employee:
        require_employee_scope(user, employee, member, fingerprint)
    return employee


@transaction.atomic
def save_profile(user, data, employee_id=None, member_id=None, *, baseline=None, reviewed=None, choices=None):
    require_hr(user)
    # 档案可关联多个经营月份，与名单调整保持先锁月份、再锁人员的顺序。
    list(Period.objects.select_for_update().order_by('pk'))
    member = get_object_or_404(scoped_members(user).select_for_update(of=('self',)), pk=member_id) if member_id else None
    employee = Employee.objects.select_for_update().get(pk=employee_id) if employee_id else None
    newly_matched = False
    if member:
        if data.get('member_version') != member.version:
            raise MemberChanged('人员资料已更新，请刷新后保存。')
        resolved = resolve_employee(user, member, data.get('identity_number', ''))
        if resolved and employee and resolved.pk != employee.pk:
            raise MemberChanged('人员关联已变化，请刷新后核对。')
        employee = employee or (Employee.objects.select_for_update().get(pk=resolved.pk) if resolved else None)
        newly_matched = bool(employee and not member.employee_id and not member.identity_hash)
    if employee:
        require_employee_scope(user, employee, member, identity_parts(data['identity_number'])[0] if data.get('identity_number') else '')
        if newly_matched:
            # 首次凭身份证找到已有主档案时，只补空白项，不覆盖尚未展示给用户的资料。
            data = data | {field: getattr(employee, field) for field in PROFILE_FIELDS
                if getattr(employee, field) not in ('', None)} | {'version': employee.version}
            merged = ProfileForm(data, instance=copy(employee))
            if not merged.is_valid():
                raise ValidationError(merged.errors.as_data())
            data = merged.cleaned_data
        elif baseline is not None:
            proposed = {field: str(data[field] or '') for field in PROFILE_FIELDS}
            merged = merge_profile(employee, baseline, proposed, reviewed or {}, choices or {})
            form = ProfileForm(merged | {'version': employee.version, 'identity_number': data.get('identity_number', '')},
                instance=copy(employee))
            if not form.is_valid():
                raise ValidationError(form.errors.as_data())
            data = form.cleaned_data
        elif data['version'] != employee.version:
            raise MemberChanged('档案已被更新，请刷新后保存。')
    elif member is None:
        raise ValidationError('请从人员名单选择需要建档的员工。')
    else:
        employee = Employee()
    identity = data.get('identity_number', '')
    fingerprint, tail = identity_parts(identity) if identity else (employee.identity_hash or (member.identity_hash if member else ''), employee.identity_tail or (member.identity_tail if member else ''))
    if not fingerprint and not employee.pk:
        raise ValidationError('请填写身份证号，用于确认同一员工并关联名单。')
    if employee.identity_hash and fingerprint != employee.identity_hash:
        raise ValidationError('不能通过修改档案更换员工身份，请先核对已有记录。')
    if member and member.identity_hash and fingerprint != member.identity_hash:
        raise ValidationError('身份证号与名单已有记录不一致，请先核对身份。')
    if fingerprint and Employee.objects.filter(identity_hash=fingerprint).exclude(pk=employee.pk).exists():
        raise ValidationError('该身份证号已有档案，请核对后使用已有档案。')
    if data.get('number') and Employee.objects.filter(number=data['number']).exclude(pk=employee.pk).exists():
        raise ValidationError('该工号已有档案，不能覆盖其他员工。')
    if member and member.name != data['name']:
        raise ValidationError('建档姓名须与名单一致；请先核对名单中的姓名。')
    changed = [field for field in PROFILE_FIELDS if getattr(employee, field) != data[field]]
    for field in PROFILE_FIELDS:
        setattr(employee, field, data[field])
    if employee.identity_hash != fingerprint:
        changed.append('identity_number')
    if not changed and employee.pk and member is None:
        return employee
    employee.identity_hash, employee.identity_tail = fingerprint, tail
    employee.version += 1
    employee.updated_at = timezone.now()
    employee.full_clean()
    employee.save()
    related = Q(employee=employee)
    if fingerprint:
        related |= Q(employee__isnull=True, identity_hash=fingerprint, name=employee.name)
    if member:
        related |= Q(pk=member.pk)
    candidates = scoped_members(user).filter(related)
    linked = []
    updated_rosters = {}
    current_month = timezone.localdate().replace(day=1)
    for row in candidates.select_for_update(of=('self',)).order_by('pk'):
        before = (row.employee_id, row.identity_hash, row.identity_tail, row.name, row.employee_number)
        if row.employee_id is None:
            same_identity = Q(employee=employee)
            if fingerprint:
                same_identity |= Q(identity_hash=fingerprint)
            if StaffingMember.objects.filter(roster__period_id=row.roster.period_id).exclude(pk=row.pk).filter(same_identity).exists():
                if member and row.pk == member.pk:
                    raise ValidationError('该员工当月已有其他人员记录，请先核对重复名单。')
                continue
            row.employee = employee
            row.identity_hash, row.identity_tail = fingerprint, tail
            linked.append(row.pk)
        # 历史月只补关联，不改写当时的姓名、工号或日快照。
        open_roster = not row.roster.period.closed and row.roster.period.month >= current_month
        current_roster = open_roster and row.roster.period.month == current_month
        if open_roster:
            row.name, row.employee_number = employee.name, employee.number or ''
            if fingerprint and not row.identity_hash:
                row.identity_hash, row.identity_tail = fingerprint, tail
        if before == (row.employee_id, row.identity_hash, row.identity_tail, row.name, row.employee_number):
            continue
        if current_roster and row.roster_id not in updated_rosters:
            prepare_day(row.roster, timezone.localdate())
            updated_rosters[row.roster_id] = row.roster
        row.version += 1
        row.save(update_fields=['employee', 'identity_hash', 'identity_tail', 'name', 'employee_number', 'version'])
        if open_roster and not current_roster:
            # 未来名单的身份信息随主档案更新，已发生日期的快照保留。
            for snapshot in row.roster.days.filter(day__gt=timezone.localdate()):
                for person in snapshot.people:
                    if person['id'] == row.pk:
                        person.update(name=row.name, employee_number=row.employee_number,
                            employee_id=row.employee_id, identity_masked=row.identity_masked, version=row.version)
                snapshot.save(update_fields=['people'])
    for roster in updated_rosters.values():
        save_day(roster, timezone.localdate())
    Audit.objects.create(user=user, action='维护员工档案', detail=dict(employee=employee.pk,
        fields=changed, linked_members=linked, version=employee.version))
    return employee


def filtered_employees(user, params, members):
    rows = visible_employees(user)
    department, query = params.get('department', ''), params.get('q', '').strip()[:100]
    org = params.get('org', '')
    if org:
        rows = rows.filter(pk__in=members.filter(roster__department__organization_id=org).values('employee_id'))
    if department:
        rows = rows.filter(pk__in=members.filter(roster__department_id=department).values('employee_id')) if department.isdigit() else rows.none()
    if query:
        rows = rows.filter(Q(name__icontains=query) | Q(number__icontains=query))
    return rows


@login_required
@never_cache
@require_http_methods(['GET'])
def directory(request):
    require_hr(request.user)
    from .views import context
    data = context(request, 'employees')
    data['shared_test_data'] = False
    department = request.GET.get('department', '')
    query = request.GET.get('q', '').strip()[:100]
    pending = request.GET.get('view') == 'pending'
    members = scoped_members(request.user).filter(roster__period=data['period'])
    if data['selected_org']:
        members = members.filter(roster__department__organization_id=data['selected_org'])
    departments = allowed_departments(request.user).filter(pk__in=members.values('roster__department_id')).order_by('team__name', 'name')
    if department:
        members = members.filter(roster__department_id=department) if department.isdigit() else members.none()
    unmatched = members.filter(employee__isnull=True)
    if query:
        unmatched = unmatched.filter(Q(name__icontains=query) | Q(employee_number__icontains=query))
    profiles = filtered_employees(request.user, request.GET, members)
    keys = unmatched.order_by().annotate(review=Value(True)).values_list('name', 'pk', 'review')
    if not pending:
        keys = keys.union(profiles.order_by().annotate(review=Value(False)).values_list('name', 'pk', 'review'), all=True)
    pagination = Paginator(keys.order_by('name', 'pk', 'review'), 30).get_page(request.GET.get('page'))
    page_keys = list(pagination.object_list)
    people = profiles.prefetch_related(Prefetch('staffing_members', queryset=members.order_by('-pk'),
        to_attr='profile_roster')).in_bulk([pk for _, pk, review in page_keys if not review])
    waiting = unmatched.in_bulk([pk for _, pk, review in page_keys if review])
    pagination.object_list = [dict(person=waiting[pk] if review else people[pk], review=review)
                              for _, pk, review in page_keys]
    data.update(pagination=pagination, pending=pending, pending_count=members.filter(employee__isnull=True).count(),
        exportable_count=profiles.count() if not pending else 0, departments=departments, department=department, search=query,
        filter_query=urlencode(dict(month=str(data['period'] or ''), org=data['selected_org'],
            department=department, q=query, view='pending' if pending else 'all')))
    return render(request, 'workforce/employees.html', data)


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def detail(request, pk=None, member_pk=None):
    require_hr(request.user)
    from .views import context
    data = context(request, 'employees')
    from_workspace = request.GET.get('source') == 'organization'
    member = get_object_or_404(scoped_members(request.user), pk=member_pk) if member_pk else None
    employee = get_object_or_404(Employee, pk=pk) if pk else None
    resolution_error = None
    if member:
        try:
            employee = resolve_employee(request.user, member, request.POST.get('identity_number', '') if request.method == 'POST' else '')
        except ValidationError as exc:
            resolution_error = exc
    if employee and not member:
        require_employee_scope(request.user, employee)
    if request.method == 'GET' and member and member.employee_id and employee:
        if from_workspace:
            return redirect(reverse('employee_profile', args=[employee.pk]) + data['query'] + '&source=organization')
        return redirect('employee_profile', pk=employee.pk)
    instance = employee or Employee(name=member.name, number=member.employee_number or None)
    initial = dict(version=instance.version, member_version=member.version if member else None,
        baseline=profile_token(request.user, instance, profile_values(instance)) if employee and not member else '')
    form = ProfileForm(request.POST if request.method == 'POST' else None, instance=instance, initial=initial, label_suffix='')
    status = 200
    conflicts, review_token = [], ''
    if request.method == 'POST':
        valid = form.is_valid()
        if resolution_error:
            form.add_error(None, resolution_error)
            valid = False
        if valid:
            try:
                baseline = read_profile_token(form.cleaned_data['baseline'], request.user, employee) if employee and form.cleaned_data['baseline'] else None
                reviewed = read_profile_token(request.POST['review'], request.user, employee, purpose='review') if employee and request.POST.get('review') else {}
                saved = save_profile(request.user, form.cleaned_data, employee.pk if employee else None, member.pk if member else None,
                    baseline=baseline, reviewed=reviewed, choices={field: request.POST.get(f'choice_{field}') for field in PROFILE_FIELDS})
            except (ValidationError, IntegrityError) as exc:
                if isinstance(exc, ProfileConflict):
                    conflicts = exc.changes
                    review_token = profile_token(request.user, employee, {change['field']: change['current'] for change in conflicts}, purpose='review')
                form.add_error(None, '档案身份或工号发生冲突，请刷新后核对。' if isinstance(exc, IntegrityError) else exc)
                status = 409 if isinstance(exc, MemberChanged) else 400
            else:
                messages.success(request, '已关联已有档案；原有资料保留，空白项已补齐。' if
                    employee and member and not member.employee_id and not member.identity_hash else '档案已保存，人员关联已更新。')
                if from_workspace:
                    return redirect(reverse('organization') + data['query'])
                return redirect(f'/employees/{saved.pk}/')
        else:
            status = 400
    current = current_members(employee) if employee else [member]
    latest = current[0] if current else None
    data.update(shared_test_data=False, employee=employee, member=member, form=form, conflicts=conflicts, review_token=review_token,
        resolution_errors=resolution_error.messages if resolution_error and request.method == 'GET' else [],
        profile_groups=[dict(title=title, fields=[form[field] for field in fields],
            has_errors=any(form[field].errors for field in fields)) for title, fields in PROFILE_GROUPS],
        current_member=latest, terms=current_terms(latest) if latest else {},
        masked_identity=instance.identity_masked or (member.identity_masked if member else ''))
    return render(request, 'workforce/employee_profile.html', data, status=status)
