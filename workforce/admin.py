from django.contrib import admin
from django import forms
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone
from . import models
from .forms import EmployeeForm


@admin.display(description='身份证号（脱敏）')
def masked_identity(obj):
    return obj.identity_masked or '待补充'

admin.site.site_header = 'HECI Team · 基础资料管理'
admin.site.site_title = 'HECI Team'
admin.site.index_title = '基础资料'
admin.site.enable_nav_sidebar = False


class AccountReviewForm(forms.ModelForm):
    workspace_enabled = forms.BooleanField(label='开通工作台试用', required=False,
        help_text='为这个账号开通现有工作台。组织与团队授权沿用现有规则；岗位模块权限尚未细分，个人薪酬与管理权限需单独授权。')
    organizations = forms.ModelMultipleChoiceField(label='授权组织', queryset=models.Organization.objects.all(),
        required=False, help_text='设置核算数据组织范围，不自动授予个人薪酬明细权限。')
    teams = forms.ModelMultipleChoiceField(label='授权团队', queryset=models.RevenueUnit.objects.filter(is_team=True),
        required=False, help_text='用于经营目标与编制编辑授权；目标只读查看沿用现有工作台规则。')

    class Meta:
        model = models.AccountApplication
        fields = ['status', 'approved_role', 'review_note']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial['approved_role'] = self.instance.requested_role
            self.fields['organizations'].initial = models.Access.objects.filter(
                user_id=self.instance.user_id).values_list('organization_id', flat=True)
            self.fields['teams'].initial = models.RevenueTeamAccess.objects.filter(
                user_id=self.instance.user_id).values_list('team_id', flat=True)
            self.initial['workspace_enabled'] = self.instance.user.has_perm('workforce.access_workspace')

    def clean(self):
        data = super().clean()
        if self.instance.pk:
            current = models.AccountApplication.objects.select_for_update().get(pk=self.instance.pk)
            if current.status != models.AccountApplication.Status.PENDING:
                raise forms.ValidationError('申请已处理，请刷新后查看审核结果。')
        if data.get('status') == models.AccountApplication.Status.APPROVED and not data.get('approved_role'):
            self.add_error('approved_role', '审核通过前请选择核定岗位角色。')
        if data.get('status') == models.AccountApplication.Status.APPROVED:
            validate_trial_scope(self, data)
            role_label = dict(models.AccountApplication.Role.choices).get(data.get('approved_role'))
            if not data.get('workspace_enabled') and role_label and Group.objects.filter(
                    name='岗位角色 · ' + role_label, permissions__content_type__app_label='workforce',
                    permissions__codename='access_workspace').exists():
                self.add_error('workspace_enabled', '该岗位分组已开通工作台，请勾选开通试用并确认授权范围。')
        return data


def validate_trial_scope(form, data):
    if data.get('workspace_enabled') and not (data.get('organizations') or data.get('teams')):
        form.add_error('workspace_enabled', '开通试用前，请至少选择一个授权组织或团队。')


def save_account_scope(user, data):
    organization_ids = {org.pk for org in data['organizations']}
    models.Access.objects.filter(user=user).exclude(organization_id__in=organization_ids).delete()
    for organization_id in organization_ids:
        models.Access.objects.get_or_create(user=user, organization_id=organization_id)
    team_ids = {team.pk for team in data['teams']}
    models.RevenueTeamAccess.objects.filter(user=user).exclude(team_id__in=team_ids).delete()
    for team_id in team_ids:
        models.RevenueTeamAccess.objects.get_or_create(user=user, team_id=team_id)
    permission = Permission.objects.get(content_type__app_label='workforce', codename='access_workspace')
    if data['workspace_enabled']:
        user.user_permissions.add(permission)
    else:
        user.user_permissions.remove(permission)


class AccountAccessForm(AccountReviewForm):
    class Meta(AccountReviewForm.Meta):
        fields = []

    def clean(self):
        data = forms.ModelForm.clean(self)
        validate_trial_scope(self, data)
        if data.get('workspace_enabled') and not self.instance.user.is_active:
            self.add_error('workspace_enabled', '账号已停用，请先在用户管理中核对账号状态。')
        if not data.get('workspace_enabled') and self.instance.user.groups.filter(
                permissions__content_type__app_label='workforce', permissions__codename='access_workspace').exists():
            self.add_error('workspace_enabled', '账号通过岗位分组获得工作台权限，请先调整对应分组权限，才能暂停试用。')
        return data


@admin.register(models.AccountApplication)
class AccountApplicationAdmin(admin.ModelAdmin):
    form = AccountReviewForm
    list_display = ['user', 'requested_role', 'status', 'approved_role', 'trial_access', 'created_at', 'reviewed_by', 'reviewed_at']
    list_filter = ['status', 'requested_role', 'approved_role']
    search_fields = ['user__username']
    list_select_related = ['user', 'reviewed_by']
    readonly_fields = ['user', 'requested_role', 'created_at', 'reviewed_by', 'reviewed_at']

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser and (obj is None or models.AccountApplication.objects.filter(
            pk=obj.pk, status=models.AccountApplication.Status.PENDING).exists())

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_fields(self, request, obj=None):
        fields = ['user', 'requested_role', 'status', 'approved_role', 'review_note', 'created_at',
                  'reviewed_by', 'reviewed_at']
        return fields + (['organizations', 'teams', 'workspace_enabled'] if obj and obj.status == 'pending' else [])

    @admin.display(description='工作台试用')
    def trial_access(self, obj):
        if obj.status != models.AccountApplication.Status.APPROVED:
            return '待审核' if obj.status == models.AccountApplication.Status.PENDING else '未开通'
        label = '已开通 · 配置' if obj.user.has_perm('workforce.access_workspace') else '未开通 · 配置'
        return format_html('<a href="{}">{}</a>',
            reverse('admin:workforce_accountapplication_access', args=[obj.pk]), label)

    def get_urls(self):
        return [path('<int:object_id>/access/', self.admin_site.admin_view(self.access_view),
            name='workforce_accountapplication_access')] + super().get_urls()

    @transaction.atomic
    def access_view(self, request, object_id):
        if not request.user.is_superuser:
            raise PermissionDenied
        application = get_object_or_404(models.AccountApplication.objects.select_for_update(), pk=object_id)
        if application.status != models.AccountApplication.Status.APPROVED:
            raise PermissionDenied('请先完成注册审核。')
        user = type(application.user).objects.select_for_update().get(pk=application.user_id)
        application.user = user
        form = AccountAccessForm(request.POST if request.method == 'POST' else None, instance=application)
        if request.method == 'POST' and form.is_valid():
            before = dict(enabled=user.has_perm('workforce.access_workspace'),
                organizations=list(models.Access.objects.filter(user=user).values_list('organization_id', flat=True)),
                teams=list(models.RevenueTeamAccess.objects.filter(user=user).values_list('team_id', flat=True)))
            save_account_scope(user, form.cleaned_data)
            models.Audit.objects.create(user=request.user, action='配置账号试用权限', detail={
                'application': application.pk, 'user': user.pk, 'before': before,
                'after': dict(enabled=form.cleaned_data['workspace_enabled'],
                    organizations=[org.pk for org in form.cleaned_data['organizations']],
                    teams=[team.pk for team in form.cleaned_data['teams']])})
            self.message_user(request, '账号试用权限已保存。')
            return redirect('admin:workforce_accountapplication_changelist')
        return TemplateResponse(request, 'admin/account_access.html', {
            **self.admin_site.each_context(request), 'title': '配置账号试用权限',
            'opts': self.model._meta, 'form': form, 'application': application})

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        user = obj.user
        if obj.status != models.AccountApplication.Status.PENDING:
            obj.reviewed_by, obj.reviewed_at = request.user, timezone.now()
            user.is_active = obj.status == models.AccountApplication.Status.APPROVED
            user.save(update_fields=['is_active'])
            if user.is_active:
                group, _ = Group.objects.get_or_create(name='岗位角色 · ' + obj.get_approved_role_display())
                user.groups.add(group)
                save_account_scope(user, form.cleaned_data)
            models.Audit.objects.create(user=request.user, action='审核注册账号', detail={
                'application': obj.pk, 'user': user.pk, 'status': obj.status,
                'requested_role': obj.requested_role, 'approved_role': obj.approved_role,
                'organizations': [org.pk for org in form.cleaned_data['organizations']] if user.is_active else [],
                'teams': [team.pk for team in form.cleaned_data['teams']] if user.is_active else [],
                'workspace_enabled': form.cleaned_data['workspace_enabled'] if user.is_active else False,
            })
        super().save_model(request, obj, form, change)


class FoundationAdmin(admin.ModelAdmin):
    list_per_page = 50

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        if obj:
            period = getattr(obj, 'period', None)
            if not period and isinstance(obj, models.Budget):
                period = obj.plan.period
            if period and period.closed:
                return False
        return super().has_change_permission(request, obj)

    def save_model(self, request, obj, form, change):
        period = getattr(obj, 'period', None)
        if isinstance(obj, models.Period):
            period = obj if obj.pk else None
        elif isinstance(obj, models.Budget):
            period = obj.plan.period
        elif isinstance(obj, models.BusinessAllocation):
            period = obj.assignment.period
        with transaction.atomic():
            if period:
                models.Period.objects.select_for_update().get(pk=period.pk)
            obj.full_clean()
            previous = type(obj).objects.filter(pk=obj.pk).values().first() if change else None
            super().save_model(request, obj, form, change)
            if isinstance(obj, models.Plan):
                models.PlanVersion.objects.get_or_create(plan=obj,version=obj.version,defaults=dict(headcount=obj.headcount,approved=obj.approved,basis=obj.basis))
            elif isinstance(obj, models.Budget):
                models.BudgetVersion.objects.get_or_create(budget=obj,version=obj.version,defaults=dict(amount=obj.amount,headcount_version=obj.plan.version,basis='管理员确认批准结果'))
            current = type(obj).objects.filter(pk=obj.pk).values().get()
            snapshot = lambda row: {k: str(v) if v is not None else None for k, v in row.items()} if row else None
            models.Audit.objects.create(user=request.user, action='管理资料更新', detail={'model': obj._meta.label, 'id': obj.pk,
                'fields': form.changed_data, 'before': snapshot(previous), 'after': snapshot(current)})


class LedgerAdmin(admin.ModelAdmin):
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(models.Organization)
class OrganizationAdmin(FoundationAdmin):
    list_display = ['code', 'name']


@admin.register(models.Employee)
class EmployeeAdmin(FoundationAdmin):
    form = EmployeeForm
    list_display = ['number', 'name', masked_identity]
    readonly_fields = [masked_identity]
    search_fields = ['number', 'name']

    def get_fields(self, request, obj=None):
        return ['number', 'name', masked_identity, 'profile_link'] if obj else ['number', 'name', 'identity_number']

    def get_readonly_fields(self, request, obj=None):
        return self.get_fields(request, obj) if obj else []

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description='维护入口')
    def profile_link(self, obj):
        return format_html('<a href="{}">打开员工档案</a>', reverse('employee_profile', args=[obj.pk]))

    def save_model(self, request, obj, form, change):
        obj.version += 1
        obj.updated_at = timezone.now()
        obj.full_clean()
        obj.save()
        models.Audit.objects.create(user=request.user, action='维护员工档案',
            detail=dict(employee=obj.pk, fields=form.changed_data, version=obj.version))


@admin.register(models.Assignment)
class AssignmentAdmin(FoundationAdmin):
    list_display = ['employee', 'period', 'organization', 'position', 'grade', 'at_start', 'at_end', 'in_headcount', 'on_duty_days', 'required_days']
    list_filter = ['period', 'organization']


@admin.register(models.Plan)
class PlanAdmin(FoundationAdmin):
    list_display = ['organization', 'period', 'position', 'grade', 'headcount', 'approved', 'version']
    list_filter = ['period', 'organization', 'approved']


@admin.register(models.CostLine)
class CostAdmin(LedgerAdmin):
    list_display = ['period', 'organization', 'employee', 'item', 'amount', 'source_system', 'source_id']
    list_filter = ['period', 'organization', 'kind']


@admin.register(models.Audit)
class AuditAdmin(LedgerAdmin):
    list_display = ['created_at', 'user', 'action']


@admin.register(models.Access)
class AccessAdmin(FoundationAdmin):
    list_display = ['user', 'organization', 'salary']


class PeriodForm(forms.ModelForm):
    closed = forms.TypedChoiceField(label='本月状态',
        choices=[('False', '开放填报'), ('True', '已关账（只读）')], coerce=lambda value: value == 'True',
        help_text='取消关账：选择“开放填报”并保存。历史数据保留，其他权限和版本规则仍然有效。')

    class Meta:
        model = models.Period
        fields = ['month', 'closed']


@admin.register(models.Period)
class PeriodAdmin(FoundationAdmin):
    form = PeriodForm
    list_display = ['month', 'month_status']

    @admin.display(description='本月状态', ordering='closed')
    def month_status(self, obj):
        return '已关账（只读）' if obj.closed else '开放填报'


@admin.register(models.Budget)
class BudgetAdmin(FoundationAdmin):
    list_display = ['plan', 'amount', 'version']


@admin.register(models.Target)
class TargetAdmin(FoundationAdmin):
    list_display = ['organization', 'period', 'metric', 'value']
    list_filter = ['period', 'organization']

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(metric='revenue')

    def formfield_for_choice_field(self, db_field, request, **kwargs):
        if db_field.name == 'metric':
            kwargs['choices'] = [choice for choice in models.Target.METRICS if choice[0] != 'revenue']
        return super().formfield_for_choice_field(db_field, request, **kwargs)


@admin.register(models.RevenueUnit)
class RevenueUnitAdmin(FoundationAdmin):
    change_form_template = 'admin/workforce/revenueunit/change_form.html'
    fields = ['name', 'is_team', 'parent']
    list_display = ['name', 'is_team', 'parent']
    list_filter = ['is_team', 'parent']

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        initial.setdefault('is_team', not initial.get('parent'))
        return initial

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def save_model(self, request, obj, form, change):
        from .revenue import record_revision, snapshot
        previous = models.RevenueUnit.objects.filter(pk=obj.pk).first()
        root_ids = {unit.pk if unit.is_team else unit.parent_id or unit.pk
                    for unit in [previous, obj] if unit}
        root_ids.discard(None)
        roots = list(models.RevenueUnit.objects.filter(pk__in=root_ids))
        unit_ids = set(root_ids) | set(models.RevenueUnit.objects.filter(parent_id__in=root_ids).values_list('pk', flat=True))
        period_ids = set(models.RevenueGoal.objects.filter(unit_id__in=unit_ids).values_list('period_id', flat=True))
        period_ids.update(models.RevenueRevision.objects.filter(team_id__in=root_ids).values_list('period_id', flat=True))
        with transaction.atomic():
            periods = list(models.Period.objects.select_for_update().filter(pk__in=period_ids).order_by('pk'))
            before = {(root.pk, period.pk): snapshot(root, period) for root in roots for period in periods}
            super().save_model(request, obj, form, change)
            for root in roots:
                root.refresh_from_db()
                for period in periods:
                    record_revision(request.user, root, period, before[root.pk, period.pk], '修改团队名称或归属')


@admin.register(models.RevenueGoal)
class RevenueGoalAdmin(LedgerAdmin):
    list_display = ['unit', 'period', 'start_date', 'end_date', 'value']
    list_filter = ['period', 'unit__parent']


@admin.register(models.StaffingDepartment)
class StaffingDepartmentAdmin(FoundationAdmin):
    list_display = ['name', 'first_organization', 'team', 'method', 'revenue_unit', 'organization', 'is_active']
    readonly_fields = ['organization']
    list_filter = ['team', 'group', 'method']
    search_fields = ['name']

    def has_add_permission(self, request):
        return not models.StaffingMember.objects.exists() and super().has_add_permission(request)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if models.StaffingMember.objects.exists():
            queryset = queryset.filter(is_active=True, staffingroster__isnull=False).distinct()
        return queryset.prefetch_related(Prefetch('staffingroster_set',
            queryset=models.StaffingRoster.objects.select_related('period').order_by('-period__month'),
            to_attr='foundation_rosters'))

    @admin.display(description='一级组织')
    def first_organization(self, obj):
        return (obj.foundation_rosters[0].first_organization if obj.foundation_rosters else '') or obj.group


@admin.register(models.StaffingRequest)
class StaffingRequestAdmin(LedgerAdmin):
    list_display = ['id', 'kind', 'department', 'period', 'position', 'count', 'status', 'created_by', 'created_at']
    list_filter = ['kind', 'status', 'period', 'department__team']
    search_fields = ['department__name', 'position']


@admin.register(models.StaffingRoster)
class StaffingRosterAdmin(LedgerAdmin):
    list_display = ['department', 'first_organization', 'period', 'people_count', 'as_of', 'source']
    list_filter = ['period', 'first_organization', 'department__team']
    list_select_related = ['department', 'period']
    search_fields = ['department__name', 'first_organization']

    @admin.display(description='实际人数')
    def people_count(self, obj):
        return sum(obj.positions.values())


@admin.register(models.StaffingApproval)
class StaffingApprovalAdmin(LedgerAdmin):
    list_display = ['department', 'period', 'headcount', 'basis', 'is_demo', 'updated_at']
    list_filter = ['period', 'is_demo', 'department__team']
    list_select_related = ['department', 'period']


@admin.register(models.PersonnelBudgetVersion)
class PersonnelBudgetVersionAdmin(LedgerAdmin):
    list_display = ['department', 'year', 'version', 'batch', 'created_at']
    list_filter = ['year', 'department__team']
    list_select_related = ['department', 'batch']
    search_fields = ['department__name', 'version']


@admin.register(models.StaffingMember)
class StaffingMemberAdmin(LedgerAdmin):
    list_display = ['name', masked_identity, 'employee_number', 'employee', 'period', 'first_organization', 'department', 'position', 'business_level', 'left_on']
    list_filter = [('employee', admin.EmptyFieldListFilter), ('left_on', admin.EmptyFieldListFilter), 'roster__period', 'roster__first_organization', 'roster__department', 'roster__department__team']
    list_select_related = ['employee', 'roster__period', 'roster__department']
    search_fields = ['name', 'employee_number', 'position', 'roster__department__name']
    empty_value_display = '待补充'

    @admin.display(description='月份', ordering='roster__period__month')
    def period(self, obj):
        return obj.roster.period

    @admin.display(description='一级组织', ordering='roster__first_organization')
    def first_organization(self, obj):
        return obj.roster.first_organization or obj.roster.department.group

    @admin.display(description='部门', ordering='roster__department__name')
    def department(self, obj):
        return obj.roster.department


@admin.register(models.StaffingRevision)
class StaffingRevisionAdmin(LedgerAdmin):
    list_display = ['department', 'version', 'user', 'created_at']
    list_filter = ['worksheet__department', 'user']
    list_select_related = ['worksheet__department', 'user']

    @admin.display(description='部门')
    def department(self, obj):
        return obj.worksheet.department or obj.worksheet.inputs.get('department', '待补充')


@admin.register(models.RevenueTeamAccess)
class RevenueTeamAccessAdmin(FoundationAdmin):
    list_display = ['user', 'team']
    list_filter = ['team']

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(models.RevenueRevision)
class RevenueRevisionAdmin(LedgerAdmin):
    list_display = ['team', 'period', 'version', 'user', 'created_at', 'action']
    list_filter = ['team', 'period']


@admin.register(models.BusinessAllocation)
class BusinessAllocationAdmin(FoundationAdmin):
    list_display = ['assignment', 'business', 'ratio']


@admin.register(models.Output)
class OutputAdmin(FoundationAdmin):
    list_display = ['organization', 'period', 'occurred_on', 'business', 'revenue']
    list_filter = ['period', 'organization']

    @transaction.atomic
    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        # Lock before Django validates the form so concurrent submissions cannot mix dates and monthly totals.
        period_id = request.POST.get('period', '')
        if request.method == 'POST' and period_id.isascii() and period_id.isdecimal() and len(period_id) <= 18:
            models.Period.objects.select_for_update().filter(pk=period_id).first()
        return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(models.ImportBatch)
class ImportBatchAdmin(LedgerAdmin):
    list_display = ['id', 'filename', 'owner', 'created_at', 'committed']

    def get_queryset(self, request):
        # 人员资料快照只能从有 HR 与人员范围校验的维护入口查看。
        return super().get_queryset(request).exclude(kind__in=['employee_export', 'employee_upload', 'staffing_members'])


@admin.register(models.Recruitment)
class RecruitmentAdmin(LedgerAdmin):
    list_display = ['plan', 'count', 'remaining', 'status', 'created_at']


@admin.register(models.MetricDefinition)
class MetricAdmin(LedgerAdmin):
    list_display = ['code', 'name', 'formula', 'version']


@admin.register(models.CostCategory)
class CategoryAdmin(LedgerAdmin):
    list_display = ['code', 'name', 'direct']


@admin.register(models.CostItem)
class ItemAdmin(LedgerAdmin):
    list_display = ['code', 'name', 'category', 'company_borne']
    list_filter = ['category']
    search_fields = ['code', 'name']


@admin.register(models.PlanVersion)
class PlanVersionAdmin(LedgerAdmin):
    list_display = ['plan', 'version', 'headcount', 'approved', 'basis', 'created_at']


@admin.register(models.BudgetVersion)
class BudgetVersionAdmin(LedgerAdmin):
    list_display = ['budget', 'version', 'headcount_version', 'amount', 'created_at']


@admin.register(models.AnnualEstimate)
class AnnualAdmin(LedgerAdmin):
    list_display = ['organization', 'year', 'position', 'grade', 'version', 'amount', 'batch']
