from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from .models import Audit, Period, StaffingApproval, StaffingDepartment
from .revenue import can_edit_team


class StaffingApprovalForm(forms.Form):
    department = forms.ModelChoiceField(queryset=StaffingDepartment.objects.filter(is_active=True))
    period = forms.ModelChoiceField(queryset=Period.objects.all())
    headcount = forms.IntegerField(label='核定编制', min_value=0, max_value=100000)
    basis = forms.CharField(label='核定依据', max_length=2000)
    version = forms.CharField(required=False, max_length=80)


def approvals_for(departments, period):
    if not period:
        return {}
    result = {}
    for approval in StaffingApproval.objects.filter(department__in=departments,
            period__month__lte=period.month).select_related('period').order_by('department_id', '-period__month'):
        result.setdefault(approval.department_id, approval)
    return result


def approval_version(approval, period):
    if not approval:
        return ''
    version = approval.updated_at.isoformat()
    return version if approval.period_id == period.pk else f'{approval.pk}:{version}'


@transaction.atomic
def save_approval(user, values, *, adjustment=None):
    period = Period.objects.select_for_update().get(pk=values['period'].pk)
    department = StaffingDepartment.objects.select_for_update(of=('self',)).select_related('team').get(pk=values['department'].pk)
    if not (user.is_superuser or department.team_id and can_edit_team(user, department.team)):
        raise PermissionDenied
    if period.closed:
        raise ValidationError('该月份已关账，不能修改核定编制。')
    if not department.is_active:
        raise ValidationError('该部门已停用，不能修改核定编制。')
    approval = StaffingApproval.objects.filter(department=department, period=period).first()
    source = approval or approvals_for([department], period).get(department.pk)
    if values['version'] != approval_version(source, period):
        raise ValidationError('核定编制已被其他操作更新，请刷新页面后重新编辑。')
    if source and not source.is_demo and values['headcount'] < source.headcount:
        from .hiring import can_review
        if not (adjustment and adjustment.kind == 'decrease' and
                adjustment.department_id == department.pk and
                adjustment.count == source.headcount - values['headcount'] and can_review(user, adjustment)):
            raise ValidationError('已生效的核定编制不能直接减少，请提交减编申请，由指定审批人审批后生效。')
    positions = values.get('position_headcounts', source.position_headcounts if source else {})
    if sum(positions.values()) > values['headcount']:
        raise ValidationError('业务组核定总数不能低于已核定的岗位名额合计。')
    before = dict(headcount=source.headcount if source else None, basis=source.basis if source else '',
                  position_headcounts=source.position_headcounts if source else {})
    approval, _ = StaffingApproval.objects.update_or_create(department=department, period=period,
        defaults=dict(headcount=values['headcount'], basis=before['basis'] if values['basis'] is None else values['basis'],
                      is_demo=False, position_headcounts=positions))
    Audit.objects.create(user=user, action='调整核定编制', detail=dict(department=department.pk,
        period=period.pk, month=str(period), name=department.name, before=before,
        after=dict(headcount=approval.headcount, basis=approval.basis, position_headcounts=positions)))
    return approval
