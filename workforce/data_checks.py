from collections import Counter
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .hiring import applications_for, applications_in_period, can_review, capacity_rows
from .models import Assignment, Budget, CostLine, Output, Period, Plan, RevenueGoal, RevenueTeamAccess, StaffingDepartment, StaffingMember, StaffingRoster
from .personnel import can_register
from .reports import budget_coverage
from .roster_carry import carry_sources
from .services import organizations
from .staffing_people import department_directory
from .views import context, page


def checklist(user, orgs, period):
    result = dict(issues=[], department_count=0, financial_org_count=0)
    if period is None:
        return result

    departments = list(StaffingDepartment.objects.filter(
        pk__in=[row['id'] for row in department_directory(user, period)],
        organization__in=orgs).select_related('team').order_by('team_id', 'group', 'pk'))
    cost_org_ids = CostLine.objects.filter(period=period).values('organization_id')
    salary_orgs = organizations(user, salary=True).filter(pk__in=orgs)
    financial_orgs = list(salary_orgs.filter(pk__in=cost_org_ids))
    result['financial_org_count'] = len(financial_orgs)
    financial_org_ids = set(salary_orgs.filter(Q(pk__in=cost_org_ids) |
        Q(pk__in=Output.objects.filter(period=period).values('organization_id')) |
        Q(pk__in=Plan.objects.filter(period=period).values('organization_id'))).values_list('pk', flat=True))
    goal_units = set(RevenueGoal.objects.filter(period=period).values_list('unit_id', flat=True))
    application_departments = set(applications_in_period(user, period).values_list('department_id', flat=True))
    rosters = {row.department_id: row for row in StaffingRoster.objects.filter(period=period, department__in=departments)}
    unlinked = {row['roster__department_id']: row['count'] for row in StaffingMember.objects.filter(
        roster__in=rosters.values(), roster__people_initialized=True, employee__isnull=True,
        left_on__isnull=True).values('roster__department_id').annotate(count=Count('pk'))}
    can_link = can_register(user)
    issues = result['issues']
    for row in capacity_rows(departments, period):
        department = row['department']
        active = (row['approved'] is not None or row['actual'] is not None or row['reserved'] or
            row['budget_version'] or department.revenue_unit_id in goal_units or
            department.pk in application_departments or department.organization_id in financial_org_ids)
        if not active:
            continue
        result['department_count'] += 1
        scope = dict(department_id=department.pk, name=department.name,
            group=' / '.join(value for value in [department.team.name if department.team else '', row['group']] if value))
        planning_url = reverse('staffing_planning') + '?' + urlencode(dict(
            month=str(period), org=department.organization_id, department=department.pk))
        if row['approved'] is None:
            issues.append(dict(scope, code='missing_approval', count=1, title='缺少核定编制',
                detail='尚无截至本月生效的真实核定记录。', impact='无法确认可招聘名额。',
                url=planning_url, action='核定编制'))
        roster = rosters.get(department.pk)
        if roster is None:
            issues.append(dict(scope, code='missing_roster', count=1, title='缺少本月花名册',
                detail='尚未导入或登记本月在岗人员。', impact='无法核对在岗人数与空缺。',
                url=planning_url, action='补充花名册'))
        elif not roster.people_initialized and row['actual']:
            issues.append(dict(scope, code='roster_details', count=1, title='花名册缺少人员明细',
                detail=f'当前只有 {row["actual"]} 人的汇总人数。', impact='无法逐人核对档案和人员变动。',
                url='', action='联系管理员导入明细'))
        if unlinked.get(department.pk):
            count = unlinked[department.pk]
            url = reverse('employees') + '?' + urlencode(dict(month=str(period), department=department.pk, view='pending'))
            issues.append(dict(scope, code='unlinked_employee', count=count, title=f'{count} 人未关联员工档案',
                detail='本月在岗人员尚未关联正式员工档案。', impact='影响人员变动记录与成本归集。',
                url=url if can_link else '', action='关联员工档案' if can_link else '联系 HR 关联档案'))

    unallocated = Counter(row['organization_id'] for row in CostLine.objects.filter(
        period=period, organization__in=financial_orgs, employee__isnull=True)
        .values('organization_id', 'item').annotate(amount=Sum('amount')).exclude(amount=0))
    plans = Plan.objects.filter(period=period, organization__in=financial_orgs)
    coverage = budget_coverage(plans,
        Assignment.objects.filter(period=period, organization__in=financial_orgs),
        Budget.objects.filter(plan__in=plans))
    for org in financial_orgs:
        scope = dict(name=org.name, group='核算组织', organization_id=org.pk)
        query = urlencode(dict(month=str(period), org=org.pk))
        if org.pk not in coverage['complete_orgs']:
            issues.append(dict(scope, code='missing_budget', count=1, title='月度批准预算不完整',
                detail='本月已有成本，预算缺失或与核定版本不一致。', impact='无法完整比较预算与实际成本。',
                url=reverse('budgets') + '?' + query + '&view=approved', action='核对月度预算'))
        if unallocated[org.pk]:
            count = unallocated[org.pk]
            issues.append(dict(scope, code='unallocated_cost', count=count, title=f'{count} 类成本未分配到人',
                detail='同科目冲销后仍有未分配金额，请核对是否需要分配。', impact='这部分成本未计入个人成本分析。',
                url=reverse('costs') + '?' + query, action='核对成本'))
    return result


def overview_tasks(user, orgs, period, selected_org):
    orgs = orgs.filter(pk__in=organizations(user))
    tasks = []
    current_open = Period.objects.filter(month=timezone.localdate().replace(day=1), closed=False).exists()
    if current_open:
        pending = applications_for(user).filter(status='pending', approver=user)
        if selected_org:
            pending = pending.filter(department__organization__in=orgs)
        for request in pending.order_by('pk'):
            if can_review(user, request):
                query = urlencode(dict(org=selected_org, view='inbox', request=request.pk))
                tasks.append(dict(title='待审核申请', name=f'{request.department.name} · {request.position}',
                    url=reverse('hiring') + '?' + query, action='审核申请'))
    review_count = len(tasks)
    if not period.closed:
        editable_groups = StaffingDepartment.objects.filter(is_active=True, organization__in=orgs)
        if not user.is_superuser:
            editable_groups = editable_groups.filter(
                team_id__in=RevenueTeamAccess.objects.filter(user=user).values('team_id'))
        editable_ids = set(editable_groups.values_list('pk', flat=True))
        issues = checklist(user, orgs, period)['issues']
        carry_ids = set(carry_sources(user, period, selected_org).values_list('department_id', flat=True))
        if carry_ids:
            query = urlencode(dict(month=str(period), org=selected_org))
            tasks.append(dict(title='沿用上月花名册', name=f'{len(carry_ids)} 个业务组', action='核对名单',
                              url=reverse('roster_carry') + '?' + query))
            issues = [issue for issue in issues if not (
                issue['code'] == 'missing_roster' and issue['department_id'] in carry_ids)]
        tasks.extend(issue for issue in issues if issue['url'] and (
            issue['code'] not in {'missing_approval', 'missing_roster'} or issue['department_id'] in editable_ids))
    return dict(tasks=tasks[:5], task_count=len(tasks), review_count=review_count,
        can_open_checklist=not selected_org or orgs.exists())


@login_required
@never_cache
@require_GET
def workspace(request):
    data = context(request, 'data_checks')
    allowed = organizations(request.user)
    data['orgs'] = data['orgs'].filter(pk__in=allowed)
    if data['selected_org'] and not data['orgs'].exists():
        raise PermissionDenied('没有该组织的访问权限。')
    data.update(org_options=allowed, shared_test_data=False,
        can_salary=organizations(request.user, salary=True).exists())
    if data['period'] is None and request.GET.get('month'):
        data['query'] = '?' + urlencode(dict(month=request.GET['month'], org=data['selected_org']))
    data['checklist'] = checklist(request.user, data['orgs'], data['period'])
    return page(request, 'data_checks', data)
