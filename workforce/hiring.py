from calendar import monthrange
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.core.exceptions import BadRequest, PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django.http import Http404, JsonResponse

from .models import (Audit, Period, PersonnelBudgetVersion, Plan, RecruitmentArrival, RecruitmentHold, RevenueTeamAccess,
                     StaffingDepartment, StaffingRequest, StaffingRoster)
from .staffing_people import MemberForm, require_team, save_member
from .staffing_requests import StaffingRequestForm, reviewer_info, reviewers_for, save_request
from .staffing_approvals import approval_version, approvals_for


class HiringRequestForm(StaffingRequestForm):
    approver = forms.ModelChoiceField(label='指定审批人', queryset=get_user_model().objects.none(), required=False)
    kind = forms.ChoiceField(label='申请类型', choices=[('recruitment', '编制内补缺'),
        ('headcount_increase', '增编申请'), ('decrease', '减编申请')])
    class Meta(StaffingRequestForm.Meta):
        fields = [*StaffingRequestForm.Meta.fields, 'channel', 'expected_on', 'approver']
        labels = {'department': '业务组', 'period': '申请月份', 'kind': '需求类型'}
        widgets = {'reason': forms.Textarea(attrs={'rows': 2}),
                   'expected_on': forms.DateInput(attrs={'type': 'date'}),
                   'job_description': forms.Textarea(attrs={'rows': 3})}

    def clean(self):
        values = super().clean()
        validate_expected(values.get('expected_on'), values.get('period'))
        if values.get('kind') in ['headcount_increase', 'decrease']:
            values['expected_on'], values['channel'], values['job_description'] = None, '', ''
            if not values.get('approver'):
                self.add_error('approver', '请选择编制调整审批人。')
        elif not values.get('job_description', '').strip():
            self.add_error('job_description', '请在招聘开始前填写岗位职责及任职要求。')
        return values


class WaitingForm(forms.ModelForm):
    name = forms.CharField(label='姓名', max_length=80)
    expected_on = forms.DateField(label='预计到岗日期', widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = RecruitmentHold
        fields = ['name', 'expected_on']

    def clean(self):
        values = super().clean()
        if values.get('expected_on') and values['expected_on'] < timezone.localdate():
            self.add_error('expected_on', '预计到岗日期不能早于今天。')
        return values


class ReviewForm(forms.Form):
    review_reason = forms.CharField(label='处理说明', max_length=1000)


class HeadcountBaselineForm(forms.Form):
    group_before = forms.IntegerField(label='当前业务组核定数', min_value=0, max_value=100000, required=False)
    position_before = forms.IntegerField(label='当前岗位核定数', min_value=0, max_value=100000, required=False)


def headcount_baseline(application, period):
    approval = approvals_for([application.department], period).get(application.department_id)
    if approval and approval.is_demo:
        approval = None
    return dict(group=approval.headcount if approval else None,
                position=approval.position_headcounts.get(application.position) if approval else None)


def adjust_headcount(user, application, payload, period):
    from .staffing_approvals import save_approval
    form = HeadcountBaselineForm(payload)
    if not form.is_valid():
        raise ValidationError(form.errors.as_text())
    source = approvals_for([application.department], period).get(application.department_id)
    real = source and not source.is_demo
    group = source.headcount if real else form.cleaned_data['group_before']
    positions = dict(source.position_headcounts) if real else {}
    position = positions.get(application.position, form.cleaned_data['position_before'])
    if group is None or position is None:
        raise ValidationError('当前编制尚未细分，请先确认业务组和该岗位的原核定数。')
    other_positions = sum(count for name, count in positions.items() if name != application.position)
    if position + other_positions > group:
        raise ValidationError('已确认的岗位名额不能超过业务组原核定总数。')
    delta = -application.count if application.kind == 'decrease' else application.count
    if not 0 <= group + delta <= 100000 or position + delta < 0:
        raise ValidationError('调整后业务组或岗位核定数不能小于0，业务组总数不能超过100000人。')
    positions[application.position] = position + delta
    save_approval(user, dict(department=application.department, period=period,
        headcount=group + delta, position_headcounts=positions,
        basis=f'{application.get_kind_display()} #{application.pk}：{application.reason}',
        version=approval_version(source, period)), adjustment=application)
    return dict(department_before=group, department_after=group + delta,
                position_before=position, position_after=position + delta,
                effective_on=timezone.localdate().isoformat(), month=str(period))


def validate_expected(day, period):
    if day and period and day < period.month:
        raise ValidationError('预计到岗日期不能早于申请月份。')


def held_in_period(period):
    if period is None:
        return RecruitmentHold.objects.none()
    end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
    return RecruitmentHold.objects.filter(created_at__date__lte=end).filter(
        Q(resolved_at__isnull=True) | Q(resolved_at__date__gt=end)
    ).exclude(arrival__effective_on__lte=end).exclude(application__kind='decrease')


def applications_for(user):
    query = StaffingRequest.objects.select_related('department__team', 'period', 'effective_period',
                                                  'created_by', 'reviewed_by', 'approver')
    if not user.is_superuser:
        query = query.filter(department__team_id__in=RevenueTeamAccess.objects.filter(user=user).values('team_id'))
    return query


def can_review(user, application):
    return bool(application.approver_id == user.pk and application.status == 'pending' and
        reviewers_for(application.created_by, application.department).filter(pk=user.pk).exists())


def applications_in_period(user, period):
    if period is None:
        return applications_for(user).none()
    end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
    arrivals = RecruitmentArrival.objects.filter(effective_on__range=(period.month, end))
    return applications_for(user).filter(
        Q(period=period) | Q(period__month__lt=period.month, status__in=['pending', 'ready', 'approved']) |
        Q(effective_period=period) | Q(pk__in=arrivals.values('application_id'))
    ).annotate(arrived=Count('arrivals'), month_arrived=Count('arrivals', filter=Q(arrivals__effective_on__range=(period.month, end))))


ADJUSTMENTS = ('headcount_increase', 'decrease')
IN_PROGRESS = ('pending', 'ready', 'approved')


def hiring_statistics(params, applications, periods, today):
    years = sorted({today.year, *(p.month.year for p in periods)}, reverse=True)
    year = next((y for y in years if str(y) == params.get('year')), today.year)
    span = params.get('span', 'year')
    quarters = {f'q{i}': f'第{i}季度' for i in range(1, 5)}
    months = {str(i): f'{i}月' for i in range(1, 13)}
    if span in quarters:
        start = (int(span[1]) - 1) * 3 + 1
        selected = range(start, start + 3)
    elif span in months:
        selected = [int(span)]
    else:
        span, selected = 'year', range(1, 13)
    first = today.replace(year=year, month=selected[0], day=1)
    last = first.replace(month=selected[-1], day=monthrange(year, selected[-1])[1])
    rows = {month: dict(month=month, requests=0, requested=0, arrivals=0, increases=0, reductions=0)
            for month in selected}
    hiring = applications.exclude(kind__in=ADJUSTMENTS)
    for row in hiring.filter(period__month__range=(first, last)).values('period__month').annotate(
            requests=Count('pk'), requested=Sum('count')):
        rows[row['period__month'].month].update(requests=row['requests'], requested=row['requested'])
    arrivals = RecruitmentArrival.objects.filter(application__in=hiring, effective_on__range=(first, last))
    for row in arrivals.values(month=TruncMonth('effective_on')).annotate(total=Count('pk')):
        rows[row['month'].month]['arrivals'] = row['total']
    changes = applications.filter(kind__in=['increase', *ADJUSTMENTS]).exclude(headcount_effect={}).annotate(
        effective=Coalesce('effective_period__month', 'period__month')).filter(effective__range=(first, last))
    for row in changes.values('effective', 'kind').annotate(total=Sum('count')):
        key = 'reductions' if row['kind'] == 'decrease' else 'increases'
        rows[row['effective'].month][key] += row['total']
    totals = {key: sum(row[key] for row in rows.values())
              for key in ('requests', 'requested', 'arrivals', 'increases', 'reductions')}
    return dict(stats_year=year, stats_years=years, span=span, spans={'year': '全年', **quarters, **months},
                stats_rows=rows.values(), totals=totals)


def can_execute(user):
    from .accounts import application_for
    profile = application_for(user)
    return user.is_superuser or bool(profile and profile.status == 'approved' and
        profile.approved_role in ['hr', 'hrbp', 'recruitment'] and user.has_perm('workforce.access_workspace'))


@login_required
@require_http_methods(['GET'])
def approvers(request):
    value = request.GET.get('department', '')
    if not value.isdigit():
        raise BadRequest('请选择业务组。')
    department = get_object_or_404(StaffingDepartment, pk=value, is_active=True)
    require_team(request.user, department.team)
    return JsonResponse({'approvers': [reviewer_info(user) for user in reviewers_for(request.user, department)]})


def capacity_rows(departments, period):
    departments = list(departments)
    approvals = {pk: row.headcount for pk, row in approvals_for(departments, period).items() if not row.is_demo}
    rosters = {row.department_id: row for row in StaffingRoster.objects.filter(
        department__in=departments, period=period).annotate(
            active_people=Count('members', filter=Q(members__left_on__isnull=True)))}
    reserved = {}
    for hold in held_in_period(period).filter(application__department__in=departments).values(
            'application__department_id').annotate(count=Count('pk')):
        reserved[hold['application__department_id']] = hold['count']
    budgets = {}
    if period:
        for record in PersonnelBudgetVersion.objects.filter(department__in=departments,
                year=period.month.year).only('department_id', 'version').order_by('pk'):
            budgets[record.department_id] = record.version
    rows = []
    for department in departments:
        roster = rosters.get(department.pk)
        actual = (roster.active_people if roster.people_initialized else sum(roster.positions.values())) if roster else None
        approved, held = approvals.get(department.pk), reserved.get(department.pk, 0)
        remaining = approved - actual - held if approved is not None and actual is not None else None
        rows.append(dict(department=department, group=(roster.first_organization or department.group) if roster else department.group,
            approved=approved, actual=actual, reserved=held,
            available=max(remaining, 0) if remaining is not None else None,
            over=max(-remaining, 0) if remaining is not None else 0,
            budget_version=budgets.get(department.pk),
            occupied_percent=min(100, actual / approved * 100) if approved and actual is not None else 0,
            reserved_percent=min(max(0, 100 - actual / approved * 100), held / approved * 100)
                if approved and actual is not None else 0))
    return rows


def overview_charts(rows, applications):
    applications = [a for a in applications if a.kind not in ADJUSTMENTS]
    arrived = sum(a.arrived for a in applications)
    total = sum(a.count if a.status in ['approved', 'completed'] else a.arrived for a in applications)
    gaps = sorted([row for row in rows if row['available'] is not None],
                  key=lambda row: (-row['available'], row['department'].pk))[:8]
    maximum = max([row['available'] for row in gaps] + [1])
    return dict(arrival=dict(arrived=arrived, total=total, percent=round(arrived / total * 100, 1) if total else 0),
        maximum=maximum,
        gaps=[dict(id=row['department'].pk, name=row['department'].name, group=row['group'],
                   available=row['available'], percent=row['available'] / maximum * 100) for row in gaps])


def position_available(application, period):
    approval = approvals_for([application.department], period).get(application.department_id)
    if approval and approval.is_demo:
        approval = None
    quota = approval.position_headcounts.get(application.position) if approval else None
    if quota is None and application.department.revenue_unit_id:
        organization_id = application.department.revenue_unit.organization_id
        if organization_id:
            quota = Plan.objects.filter(organization_id=organization_id, period=period,
                position=application.position, approved=True).aggregate(total=Sum('headcount'))['total']
    if quota is None:
        if approval and approval.position_headcounts:
            raise ValidationError(f'该业务组已按岗位核定，但“{application.position}”尚无核定名额。'
                '请核对岗位名称；确需新增岗位名额时，先完成编制调整申请。')
        return None
    roster = StaffingRoster.objects.filter(department=application.department, period=period).first()
    if roster is None:
        return None
    actual = roster.members.filter(position=application.position, left_on__isnull=True).count() if roster.people_initialized else roster.positions.get(application.position, 0)
    held = held_in_period(period).filter(application__department=application.department,
        application__position=application.position).count()
    return quota - actual - held


def validate_recruitment_capacity(application, period):
    row = capacity_rows([application.department], period)[0]
    if row['approved'] is None:
        raise ValidationError(f'“{application.department.name}”尚无真实业务组核定编制，请先在编制测算中核定。')
    if row['actual'] is None:
        raise ValidationError(f'“{application.department.name}”缺少{period}的花名册，请先导入或登记本月在岗人员。')
    remaining = position_available(application, period)
    if row['available'] < application.count:
        raise ValidationError(f'业务组可招聘名额不足：当前可招{row["available"]}人，本次提交{application.count}人。'
            '请减少申请人数，或先完成编制调整申请。')
    if remaining is not None and remaining < application.count:
        raise ValidationError(f'“{application.position}”岗位可招聘名额不足：当前可招{max(remaining, 0)}人，'
            f'本次提交{application.count}人。请核对岗位名额或先完成编制调整申请。')


def position_rows(department, period, organizations, group_available):
    from .staffing_dashboard import department_rows
    jobs = department_rows(StaffingDepartment.objects.filter(pk=department.pk), period, organizations,
        roster_allowed=True, roster_department_ids={department.pk})[0]['jobs']
    holds = dict(held_in_period(period).filter(application__department=department).values(
        'application__position').annotate(count=Count('pk')).values_list('application__position', 'count'))
    by_name = {job['name']: job for job in jobs}
    roster = StaffingRoster.objects.filter(department=department, period=period).first()
    if roster and roster.people_initialized:
        actual = dict(roster.members.filter(left_on__isnull=True).values('position').annotate(
            count=Count('pk')).values_list('position', 'count'))
        for name in actual:
            by_name.setdefault(name, dict(name=name, approved=None, actual=0))
        for job in by_name.values():
            job['actual'] = actual.get(job['name'], 0)
    for name in holds:
        by_name.setdefault(name, dict(name=name, approved=None, actual=None))
    real = approvals_for([department], period).get(department.pk)
    for job in by_name.values():
        if real and real.is_demo:
            job['approved'] = None
        job['reserved'] = holds.get(job['name'], 0)
        remaining = (job['approved'] - job['actual'] - job['reserved']
            if job['approved'] is not None and job['actual'] is not None else None)
        job['available'] = min(group_available, max(0, remaining)) if (
            remaining is not None and group_available is not None) else None
        job['over'] = max(0, -remaining) if remaining is not None else 0
    return sorted(by_name.values(), key=lambda job: job['name'])


@transaction.atomic
def process(user, application_id, action, payload):
    reference = get_object_or_404(StaffingRequest, pk=application_id)
    today = timezone.localdate()
    current = Period.objects.filter(month=today.replace(day=1)).first()
    if current is None:
        raise ValidationError(f'{today:%Y-%m} 未建立，暂不能办理招聘。')
    if 'processing_month' in payload and payload['processing_month'] != str(current):
        raise ValidationError(f'办理月份已变更为 {current}，请核对后重新确认。')
    period = current
    if action == 'arrive':
        arrival_day = forms.DateField().clean(payload.get('effective_on'))
        start = reference.effective_period.month if reference.effective_period_id else reference.period.month
        if arrival_day < start:
            raise ValidationError('实际到岗日期不能早于需求生效月份。')
        period = Period.objects.filter(month=arrival_day.replace(day=1)).first()
        if period is None:
            raise ValidationError(f'到岗月份 {arrival_day:%Y-%m} 未建立，请先建立该月并核对花名册。')
    locked = {row.pk: row for row in Period.objects.select_for_update().filter(
        pk__in={reference.period_id, current.pk, period.pk}).order_by('month', 'pk')}
    period, current = locked[period.pk], locked[current.pk]
    StaffingDepartment.objects.select_for_update().get(pk=reference.department_id)
    application = StaffingRequest.objects.select_for_update(of=('self',)).select_related(
        'department__team', 'period').get(pk=reference.pk)
    require_team(user, application.department.team)
    if action in ['start', 'wait', 'release', 'arrive'] and not can_execute(user):
        raise PermissionDenied('请由有本团队权限的人事（HR、HRBP、招聘专员）执行招聘。')
    if action == 'arrive':
        start = application.effective_period.month if application.effective_period_id else application.period.month
        if arrival_day < start:
            raise ValidationError('实际到岗日期不能早于需求生效月份。')
    if period.closed or current.closed:
        raise ValidationError(f'{current if current.closed else period} 已关账，不能处理招聘。')
    hold = None
    before = dict(status=application.status, stage=application.stage, channel=application.channel,
                  approver_id=application.approver_id,
                  expected_on=application.expected_on.isoformat() if application.expected_on else '')
    if action in ['approve', 'reject'] and (application.approver_id != user.pk or not
            reviewers_for(application.created_by, application.department).filter(pk=user.pk).exists()):
        raise PermissionDenied('只有当前指定审批人可以处理这条待审批申请。')
    if action == 'cancel' and not (user.is_superuser or user.pk in [application.created_by_id, application.approver_id]
            or application.kind == 'recruitment' and can_execute(user)):
        raise PermissionDenied('只有申请人、指定审批人或管理员可以取消需求。')
    if action == 'assign':
        if application.status != 'pending' or not (user.is_superuser or user.pk == application.created_by_id):
            raise PermissionDenied('只有申请人或管理员可以指定待审批申请的审批人。')
        candidate = payload.get('approver', '')
        if not str(candidate).isdigit():
            raise ValidationError('请选择指定审批人。')
        application.approver = reviewers_for(application.created_by, application.department).filter(pk=candidate).first()
        if application.approver is None:
            raise ValidationError('审批人无效或不在团队授权范围内。')
    if action in ['approve', 'reject', 'cancel']:
        form = ReviewForm(payload)
        if not form.is_valid():
            raise ValidationError(form.errors.as_text())
        if application.status not in (['pending'] if action != 'cancel' else ['pending', 'ready', 'approved']):
            raise ValidationError('需求状态已变化，请刷新后处理。')
        if action == 'approve':
            if not application.department.is_active:
                raise ValidationError('该业务组已停用。')
            if application.kind in ['increase', 'headcount_increase', 'decrease']:
                application.headcount_effect = adjust_headcount(user, application, payload, period)
            if application.kind != 'headcount_increase':
                row = capacity_rows([application.department], period)[0]
                if row['available'] is None:
                    raise ValidationError('请先完成真实核定编制和本月在岗人数核对。')
                if application.kind == 'decrease' and row['over']:
                    raise ValidationError('减编只能减少空缺名额，请先完成离职或释放待到岗名额。')
                if application.kind != 'decrease' and row['available'] < application.count:
                    raise ValidationError('可招聘名额不足；超编需求须先完成特批并调整核定编制。')
                position_remaining = position_available(application, period)
                needed = 0 if application.kind == 'decrease' else application.count
                if position_remaining is not None and position_remaining < needed:
                    raise ValidationError('该岗位可招聘名额不足，请先核对岗位核定编制。')
            application.reviewed_by, application.reviewed_at = user, timezone.now()
            application.effective_period = period
        elif action == 'reject':
            application.reviewed_by, application.reviewed_at = user, timezone.now()
        application.status = {'approve': 'approved', 'reject': 'rejected', 'cancel': 'cancelled'}[action]
        if action == 'approve' and application.kind in ['headcount_increase', 'decrease']:
            application.status = 'completed'
        application.review_reason = form.cleaned_data['review_reason']
        if action == 'cancel':
            application.holds.filter(status='waiting').update(status='released', resolved_by=user,
                resolved_at=timezone.now(), release_reason=application.review_reason)
    elif action == 'start':
        if application.kind != 'recruitment' or application.status not in ['ready', 'pending']:
            raise ValidationError('只有待人事执行的招聘材料可以开始招聘。')
        if not application.department.is_active or not application.job_description.strip():
            raise ValidationError('请确认业务组有效且招聘材料包含岗位职责及任职要求。')
        validate_recruitment_capacity(application, period)
        application.status, application.effective_period = 'approved', period
    elif action in ['wait', 'release', 'arrive']:
        if application.status != 'approved' or application.kind in ['headcount_increase', 'decrease']:
            raise ValidationError('只有审核通过、尚未完成的需求可以登记待到岗或处理占编。')
        if not application.department.is_active and action != 'release':
            raise ValidationError('该业务组已停用。')
        start = application.effective_period.month if application.effective_period_id else application.period.month
        if period.month < start:
            raise ValidationError('需求尚未生效。')
        if action == 'wait':
            form = WaitingForm(payload)
            if not form.is_valid():
                raise ValidationError(form.errors.as_text())
            if application.arrivals.count() + application.holds.filter(status='waiting').count() >= application.count:
                raise ValidationError('待到岗及已到岗人数不能超过申请人数。')
            row = capacity_rows([application.department], period)[0]
            remaining = position_available(application, period)
            if row['available'] is None or row['available'] < 1 or (remaining is not None and remaining < 1):
                raise ValidationError('该岗位或业务组没有可占用名额，请先核对编制和在岗人数。')
            hold = RecruitmentHold.objects.create(application=application, created_by=user, **form.cleaned_data)
        else:
            hold_id = payload.get('hold', '')
            if not str(hold_id).isdigit():
                raise ValidationError('请选择待到岗人员。')
            hold = application.holds.select_for_update().filter(pk=hold_id, status='waiting').first()
            if hold is None:
                raise ValidationError('该待到岗记录已处理或不属于当前申请。')
        if action == 'release':
            form = ReviewForm(payload)
            if not form.is_valid():
                raise ValidationError(form.errors.as_text())
            hold.status, hold.release_reason = 'released', form.cleaned_data['review_reason']
        elif action == 'arrive':
            if arrival_day < timezone.localtime(hold.created_at).date():
                raise ValidationError('实际到岗日期不能早于待到岗登记日期。')
            row = capacity_rows([application.department], period)[0]
            if row['available'] is None or row['over']:
                raise ValidationError('当前编制不足或人数待核对，请先核对编制。')
            position_remaining = position_available(application, period)
            if position_remaining is not None and position_remaining < 0:
                raise ValidationError('该岗位编制已不足，请先核对岗位核定编制。')
            arrived = application.arrivals.count()
            if arrived >= application.count:
                raise ValidationError('该需求已全部到岗。')
            values = payload.copy()
            if hold.name and payload.get('name', '').strip() != hold.name:
                raise ValidationError('到岗姓名应与待到岗登记一致；更换人选请先释放再登记。')
            values.update(department=application.department_id, period=period.pk, position=application.position)
            form = MemberForm(values)
            if not payload.get('effective_on') or not form.is_valid():
                raise ValidationError('请填写姓名及有效的实际到岗日期。' if not payload.get('effective_on') else form.errors.as_text())
            member = save_member(user, form.cleaned_data)
            arrival = RecruitmentArrival.objects.create(application=application, member=member, hold=hold,
                effective_on=form.cleaned_data['effective_on'], created_by=user)
            from .personnel import record_movement
            from .staffing_history import member_state
            record_movement(user, member, 'arrival', arrival.effective_on, {}, member_state(member),
                            f'arrival-{arrival.pk}', f'招聘需求 #{application.pk} 确认到岗')
            hold.status, hold.name = 'arrived', member.name
            application.status = 'completed' if arrived + 1 == application.count else 'approved'
        if action in ['release', 'arrive']:
            hold.resolved_by, hold.resolved_at = user, timezone.now()
            hold.save()
    elif action != 'assign':
        raise ValidationError('未知的招聘操作。')
    application.save()
    Audit.objects.create(user=user, action='招聘到岗登记' if action == 'arrive' else '招聘需求处理', detail=dict(
        request_id=application.pk, department_id=application.department_id, period=period.pk,
        operation=action, before=before, after=dict(status=application.status, stage=application.stage,
        approver_id=application.approver_id,
        headcount_effect=application.headcount_effect,
        channel=application.channel, expected_on=application.expected_on.isoformat() if application.expected_on else ''),
        reason=hold.release_reason if action == 'release' else application.review_reason
            if action in ['approve', 'reject', 'cancel'] else '',
        hold_id=hold.pk if hold else None, hold_name=hold.name if hold else '',
        member_id=member.pk if action == 'arrive' else None))
    return application


@login_required
@require_http_methods(['GET', 'POST'])
def workspace(request):
    from .views import context
    data = context(request, 'hiring')
    current_period = data['current_period']
    operations_open = bool(current_period and not current_period.closed)
    departments = StaffingDepartment.objects.filter(is_active=True).select_related('team')
    if not request.user.is_superuser:
        departments = departments.filter(team_id__in=RevenueTeamAccess.objects.filter(user=request.user).values('team_id'))
    selected_org = data['selected_org']
    selected_department = request.GET.get('department', '')
    if selected_org:
        scoped_department = departments.filter(organization_id=selected_org).first()
        selected_department = str(scoped_department.pk) if scoped_department else ''
    selected = None
    chosen = request.POST.get('request') if request.method == 'POST' else request.GET.get('request')
    if chosen:
        if not chosen.isdigit():
            raise BadRequest('需求编号格式错误。')
        selected = get_object_or_404(StaffingRequest, pk=chosen)
        require_team(request.user, selected.department.team)
        if selected_org and str(selected.department.organization_id) != selected_org:
            raise Http404
    view = request.GET.get('view', 'overview')
    if view == 'stats' and request.method == 'POST':
        raise BadRequest('招聘统计仅供查询。')
    if view not in ['overview', 'my', 'inbox', 'execution', 'adjustments', 'stats']:
        view = 'overview'
    applications = applications_for(request.user)
    scope = {'org': selected_org}
    if selected_department:
        if not selected_department.isdigit() or not departments.filter(pk=selected_department).exists():
            raise PermissionDenied('没有该业务组的操作权限。')
        applications = applications.filter(department_id=selected_department)
        if not selected_org:
            scope['department'] = selected_department
    elif selected_org:
        applications = applications.filter(department__organization_id=selected_org)

    inbox = applications.filter(status='pending', approver=request.user)
    mine = applications.filter(created_by=request.user)
    data.update(hiring_scope='?' + urlencode(scope), hiring_view=view, selected_department=selected_department,
                my_count=mine.count(), inbox_count=inbox.count())
    data['department_options'] = [dict(department=d, group=d.group) for d in departments]
    if view == 'stats':
        data.update(hiring_statistics(request.GET, applications, data['periods'], data['today']))
        return render(request, 'workforce/hiring.html', data)

    initial_kind = request.GET.get('kind', 'recruitment')
    if initial_kind in ['overstaffing', 'increase']:
        initial_kind = 'headcount_increase'
    if initial_kind not in dict(StaffingRequest._meta.get_field('kind').choices):
        initial_kind = 'recruitment'
    form = HiringRequestForm(request.POST if request.method == 'POST' and request.POST.get('action') == 'create' else None,
        initial={'period': current_period, 'kind': initial_kind, 'department': selected_department,
                 'position': request.GET.get('position', '')})
    form_kind = request.POST.get('kind', initial_kind)
    adjustment_form = form_kind in ADJUSTMENTS
    form.fields['kind'].choices = [choice for choice in form.fields['kind'].choices
        if (choice[0] != 'recruitment') == adjustment_form]
    form.fields['department'].queryset = departments
    form.fields['period'].queryset = Period.objects.filter(pk=current_period.pk) if current_period else Period.objects.none()
    form.fields['department'].label_from_instance = lambda department: (
        f"{department.team.name if department.team else '共享支持'} / "
        f"{department.group or '待确认归属'} / {department.name}")
    form_department = request.POST.get('department') or selected_department
    if str(form_department).isdigit():
        candidate_department = departments.filter(pk=form_department).first()
        if candidate_department:
            form.fields['approver'].queryset = reviewers_for(request.user, candidate_department)
    form.fields['approver'].label_from_instance = lambda user: (
        f"{reviewer_info(user)['name']} · {reviewer_info(user)['role_label']}")
    errors, status = [], 200
    if request.method == 'POST':
        try:
            if request.POST.get('action') == 'create':
                if not operations_open:
                    state = '已关账' if current_period else '未建立'
                    raise ValidationError(f"{data['today']:%Y-%m} {state}，暂不能提交申请。")
                if request.POST.get('period') != str(current_period.pk):
                    raise ValidationError(f'申请月份应为 {current_period}，请刷新后重新提交。')
                if not form.is_valid():
                    raise ValidationError(form.errors.as_text())
                selected = save_request(request.user, form.cleaned_data)
            else:
                if selected is None:
                    raise ValidationError('请选择招聘需求。')
                selected = process(request.user, selected.pk, request.POST.get('action'), request.POST)
            messages.success(request, ('招聘材料已提交，人事可直接开始招聘。' if selected.status == 'ready'
                else '编制调整申请已发送给指定审批人。') if request.POST.get('action') == 'create' else '已保存。')
            return redirect(reverse('hiring') + '?' + urlencode({'request': selected.pk,
                'org': selected_org if str(selected.department.organization_id) == selected_org else '',
                'view': 'my' if request.POST.get('action') == 'create' else view}))
        except ValidationError as exc:
            errors, status = exc.messages, 400
    if view == 'overview':
        groups = departments.filter(pk=selected_department) if selected_department else departments
        rows = capacity_rows(groups, current_period) if not selected_org or selected_department else []
        active = applications.filter(status__in=IN_PROGRESS).annotate(arrived=Count('arrivals'))
        waiting = RecruitmentHold.objects.filter(application__in=applications, status='waiting')
        available = [row['available'] for row in rows if row['available'] is not None]
        data.update(capacity_rows=rows, available=sum(available) if available else None,
            unknown=len(rows) - len(available), over_groups=sum(bool(row['over']) for row in rows),
            hiring_charts=overview_charts(rows, active), reserved=waiting.count(),
            waiting_holds=waiting.select_related('application__department').order_by('expected_on', 'pk')[:5],
            position_rows=position_rows(rows[0]['department'], current_period, data['orgs'], rows[0]['available'])
                if selected_department and current_period else [])

    filtered = applications
    if view == 'my':
        filtered = mine
    elif view == 'inbox':
        filtered = inbox
    elif view == 'execution':
        filtered = applications.exclude(kind__in=ADJUSTMENTS)
    elif view == 'adjustments':
        filtered = applications.filter(kind__in=ADJUSTMENTS)
    statuses = StaffingRequest._meta.get_field('status').choices
    default_status = 'all' if view == 'my' else 'active'
    chosen_status = request.GET.get('status', default_status)
    if view == 'inbox':
        chosen_status = 'pending'
    if chosen_status not in ('all', 'active', 'history') and chosen_status not in dict(statuses):
        chosen_status = default_status
    if chosen_status == 'active':
        filtered = filtered.filter(status__in=IN_PROGRESS)
    elif chosen_status == 'history':
        filtered = filtered.exclude(status__in=IN_PROGRESS)
    elif chosen_status != 'all':
        filtered = filtered.filter(status=chosen_status)
    search = request.GET.get('q', '').strip()[:80]
    if search:
        filtered = filtered.filter(position__icontains=search)
    if selected:
        selected = applications_for(request.user).annotate(arrived=Count('arrivals')).get(pk=selected.pk)
    from django.core.paginator import Paginator
    application_page = Paginator(filtered.order_by('-created_at', '-pk'), 12).get_page(request.GET.get('page'))
    data.update(search=search,
        applications=application_page.object_list, application_page=application_page,
        application_count=application_page.paginator.count, selected_application=selected,
        selected_status=chosen_status, statuses=statuses,
        request_form=form, errors=errors, new_request=request.GET.get('new') == '1' or form.is_bound,
        waiting_form=WaitingForm(),
        selected_holds=selected.holds.all() if selected else [],
        selected_arrivals=selected.arrivals.select_related('member', 'created_by') if selected else [],
        adjustment_form=adjustment_form,
        can_execute_selected=bool(selected and can_execute(request.user)),
        can_review_selected=bool(selected and can_review(request.user, selected)),
        can_cancel_selected=bool(selected and (request.user.is_superuser or
            request.user.pk in [selected.created_by_id, selected.approver_id] or
            selected.kind == 'recruitment' and can_execute(request.user))),
        selected_approver=reviewer_info(selected.approver) if selected and selected.approver_id else None,
        selected_applicant=reviewer_info(selected.created_by) if selected else None,
        headcount_baseline=headcount_baseline(selected, current_period)
            if selected and selected.kind in ['increase', 'headcount_increase', 'decrease'] else None,
        headcount_delta=-selected.count if selected and selected.kind == 'decrease' else selected.count if selected else 0,
        hiring_operations_open=operations_open,
        assignment_options=[reviewer_info(user) for user in reviewers_for(selected.created_by, selected.department)]
            if selected and selected.status == 'pending' and
            (request.user.is_superuser or request.user.pk == selected.created_by_id) else [],
        review_events=Audit.objects.filter(detail__request_id=selected.pk).select_related('user').order_by('created_at')
            if selected else [])
    return render(request, 'workforce/hiring.html', data, status=status)
