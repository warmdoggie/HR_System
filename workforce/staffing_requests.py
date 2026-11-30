from django import forms
from django.core.exceptions import PermissionDenied
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Audit, Period, RevenueTeamAccess, StaffingDepartment, StaffingRequest
from .revenue import can_edit_team
from .company_scope import current_company_id


def reviewers_for(applicant, department):
    teams = RevenueTeamAccess.objects.filter(team_id=department.team_id).values('user_id') if department.team_id else []
    workspace = (Q(account_application__isnull=True) |
        Q(user_permissions__content_type__app_label='workforce', user_permissions__codename='access_workspace') |
        Q(groups__permissions__content_type__app_label='workforce', groups__permissions__codename='access_workspace'))
    approved = Q(account_application__isnull=True) | Q(account_application__status='approved')
    return get_user_model().objects.filter(is_active=True,
        companymembership__company_id=current_company_id()).exclude(pk=applicant.pk).filter(
        Q(is_superuser=True) | (Q(pk__in=teams) & workspace & approved)
    ).select_related('account_application').distinct().order_by('username', 'pk')


def reviewer_info(user):
    from .accounts import application_for
    profile = application_for(user)
    role = 'admin' if user.is_superuser else profile.approved_role if profile else 'member'
    label = '系统管理员' if user.is_superuser else profile.get_approved_role_display() if profile else '成员'
    return dict(id=user.pk, name=user.get_full_name() or user.username, role=role, role_label=label)


class StaffingRequestForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = StaffingDepartment.objects.filter(is_active=True)

    class Meta:
        model = StaffingRequest
        fields = ['kind', 'department', 'period', 'position', 'count', 'reason', 'job_description']

    def clean_count(self):
        count = self.cleaned_data['count']
        if count < 1:
            raise forms.ValidationError('申请人数至少为 1 人。')
        return count


@transaction.atomic
def save_request(user, values):
    values = dict(values)
    if values['kind'] in ['increase', 'overstaffing']:
        values['kind'] = 'headcount_increase'
    department = StaffingDepartment.objects.select_related('team').get(pk=values['department'].pk)
    if not (user.is_superuser or department.team_id and can_edit_team(user, department.team)):
        raise PermissionDenied
    period = Period.objects.select_for_update().get(pk=values['period'].pk)
    department = StaffingDepartment.objects.select_for_update().get(pk=department.pk)
    if not department.is_active:
        raise forms.ValidationError('该业务组已停用。')
    if period.month != timezone.localdate().replace(day=1):
        raise forms.ValidationError('请在当前经营月份提交材料或编制调整申请。')
    if period.closed:
        raise forms.ValidationError('该月份已关账，不能提交申请。')
    if values['kind'] == 'recruitment' and not values.get('job_description', '').strip():
        raise forms.ValidationError('请在招聘开始前填写岗位职责及任职要求。')
    if values['kind'] == 'recruitment':
        from .hiring import validate_recruitment_capacity
        validate_recruitment_capacity(StaffingRequest(**values), period)
        values.update(approver=None, status='ready')
    else:
        values.update(job_description='', expected_on=None, channel='')
        if not values.get('approver'):
            raise forms.ValidationError('编制调整申请必须指定审批人，请从招聘与到岗的编制调整入口提交。')
    approver = values.get('approver')
    if approver and not reviewers_for(user, department).filter(pk=approver.pk).exists():
        raise forms.ValidationError('请选择其他有本团队权限的有效审批人。')
    application = StaffingRequest.objects.create(**dict(values, department=department, period=period), created_by=user)
    Audit.objects.create(user=user, action=application.get_kind_display(),
                         detail=dict(request_id=application.pk, department_id=department.pk,
                                     position=application.position, count=application.count, status=application.status))
    return application
