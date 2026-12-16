import csv
import hashlib
import io
from calendar import monthrange
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlencode
from zipfile import BadZipFile

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model, login
from django.core.exceptions import BadRequest, PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET
from django.views.decorators.http import require_http_methods
from openpyxl import load_workbook

from . import reports, importing, cost_workbooks
from .forms import OwnerSetupForm, TargetForm, TimeAnalysisForm
from .models import (AccountSetup, Assignment, Audit, BusinessAllocation, CostItem, CostLine, ImportBatch, Period,
                     Target, RevenueUnit, RevenueGoal, RevenueRevision)
from .services import (IMPORT_COLUMNS, ITEMS, commit_import, open_period,
                       organizations, preview_import, shared_test_data, target_result)


def health(request):
    from django.db import connection
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1')
    return HttpResponse('ok', content_type='text/plain')


@never_cache
def csrf_failure(request, reason=''):
    match = request.resolver_match
    retry_url = reverse('account_setup', kwargs=match.kwargs) if match and match.url_name == 'account_setup' else reverse('login')
    response = render(request, 'registration/csrf_failure.html', {'retry_url': retry_url}, status=403)
    response['Referrer-Policy'] = 'strict-origin'
    return response


@never_cache
@sensitive_post_parameters('password1', 'password2')
def account_setup(request, token):
    with transaction.atomic():
        setup = AccountSetup.objects.select_for_update().filter(pk=1).first()
        digest = hashlib.sha256(token.encode()).hexdigest()
        if not setup or setup.completed or not setup.token_digest or not constant_time_compare(digest, setup.token_digest):
            raise Http404
        if get_user_model().objects.filter(is_active=True).exists():
            raise PermissionDenied('已有可用账号，初始化入口已关闭。')
        form = OwnerSetupForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            user = form.save(commit=False)
            user.is_staff = user.is_superuser = True
            user.save()
            setup.completed, setup.token_digest = True, ''
            setup.save(update_fields=['completed', 'token_digest'])
            Audit.objects.create(user=user, action='自主设置管理员', detail={'user': user.pk})
            login(request, user, backend='django.contrib.auth.backends.ModelBackend')
            messages.success(request, '账号设置完成，之后请使用你刚设置的账号和密码登录。')
            return redirect('overview')
    response = render(request, 'registration/setup.html', {'form': form})
    response['Referrer-Policy'] = 'strict-origin'
    return response


def post_id(request, field):
    value = request.POST.get(field, '')
    if not value.isdigit():
        raise BadRequest('记录编号格式错误')
    return int(value)


OPERATING_SECTIONS = ('overview', 'organization', 'movements', 'hiring')


@login_required
@require_http_methods(['POST'])
@transaction.atomic
def create_current_period(request):
    if not request.user.is_staff or not request.user.has_perm('workforce.add_period'):
        raise PermissionDenied
    section = request.POST.get('section')
    month = timezone.localdate().replace(day=1)
    if section not in OPERATING_SECTIONS or request.POST.get('month') != month.strftime('%Y-%m'):
        return HttpResponseBadRequest('月份已变化，请刷新页面后重试。')
    period, created = Period.objects.get_or_create(month=month)
    if created:
        Audit.objects.create(user=request.user, action='建立经营月份', detail={'period': period.pk, 'month': str(period)})
        messages.success(request, f'已建立 {period}。')
    query = request.GET.copy()
    if section == 'hiring':
        query.pop('month', None)
    else:
        query['month'] = str(period)
    return redirect(reverse(section) + '?' + query.urlencode())


def context(request, section, salary=False):
    shared = request.method in {'GET', 'HEAD'} and shared_test_data(request.user)
    allowed = organizations(request.user, salary=salary, shared=shared)
    all_allowed = organizations(request.user, shared=shared)
    salary_allowed = allowed if salary else organizations(request.user, salary=True, shared=shared)
    org_id = request.GET.get('org', '')
    if org_id:
        if not org_id.isdigit() or not allowed.filter(pk=org_id).exists():
            raise PermissionDenied('没有该组织的访问权限。')
        selected = allowed.filter(pk=org_id)
    else:
        selected = allowed
    if salary and not selected.exists() and not shared:
        raise PermissionDenied('你没有薪酬明细权限，请联系管理员。')
    today = timezone.localdate()
    this_month = today.replace(day=1)
    periods = Period.objects.all()
    month = '' if section == 'hiring' else request.GET.get('month', '')
    if section == 'headcount' and request.GET.get('date'):
        try:
            day = datetime.strptime(request.GET['date'], '%Y-%m-%d').date()
        except ValueError:
            raise BadRequest('日期格式应为 YYYY-MM-DD')
        if day.isoformat() != request.GET['date']:
            raise BadRequest('日期格式应为 YYYY-MM-DD')
        month = day.strftime('%Y-%m')
    if month:
        try:
            month_date = datetime.strptime(month, '%Y-%m').date()
        except ValueError:
            raise BadRequest('月份格式应为 YYYY-MM')
        period = periods.filter(month=month_date).first()
    else:
        period = periods.filter(month__lte=this_month).first() or periods.last()
    # 未建立月份的页面显示空状态，不隐式创建经营数据。
    scope_month = str(period) if period else month
    query = f'?month={scope_month}&org={org_id}' if scope_month else f'?org={org_id}'
    operating = section in OPERATING_SECTIONS
    current_period = next((p for p in periods if p.month == this_month), None) if operating else None
    return dict(section=section, orgs=selected, org_options=all_allowed, selected_org=org_id,
                period=period, periods=periods, query=query, demo=settings.DEMO_MODE,
                today=today, this_month=this_month, operating=operating, current_period=current_period,
                missing_month=month if not period else '',
                shared_test_data=shared,
                can_salary=salary_allowed.exists(),
                can_salary_in_scope=salary_allowed.filter(pk=org_id).exists() if org_id else salary_allowed.exists())


def page(request, template, data):
    return render(request, f'workforce/{template}.html', data)


@login_required
def overview(request):
    from .operating import overview_data

    data = context(request, 'overview')
    detailed = request.GET.get('view') == 'details'
    period = data['period']
    if period:
        data['operations'] = overview_data(request.user, data['orgs'], period, filtered=bool(data['selected_org']))
        data['summary'] = reports.summary(data['operations']['financial_orgs'], period)
        cost_complete = (bool(data['operations']['rows']) and not data['operations']['missing_costs']
            and data['summary']['cost_organizations'] == len(data['operations']['financial_orgs']))
        data['cost_incomplete'] = (data['summary']['has_costs'] and
            data['summary']['cost_organizations'] < len(data['operations']['financial_orgs']))
        data['finance_insights'] = dict(
            remaining=data['summary']['remaining'] if cost_complete else None,
            cost_rate=data['summary']['cost_rate'] if cost_complete else None)
        data['finance_insights']['has_data'] = any(value is not None for value in (
            data['summary']['budget'], data['summary']['per_capita'], *data['finance_insights'].values()))
        if detailed:
            from .operating import overview_charts, organization_visuals, cost_waterfall

            data['charts'] = overview_charts(data['operations'])
            data['organization_visuals'] = organization_visuals(data['operations']['rows'], period)
            data['waterfall'] = cost_waterfall(data['operations']['financial_orgs'], period)
            history = list(Period.objects.filter(month__lte=period.month).order_by('-month')[:6])[::-1]
            data['trend'] = [dict(period=p, **reports.summary(
                overview_data(request.user, data['orgs'], p, filtered=bool(data['selected_org']))['financial_orgs'], p)) for p in history]
            data['has_financial_trend'] = any(row['has_costs'] or row['budget'] is not None for row in data['trend'])
            data['financial_chart'] = [dict(month=str(row['period']),
                cost=row['cost'] if row['has_costs'] else None, budget=row['budget']) for row in data['trend']]
        else:
            from .data_checks import overview_tasks

            data.update(overview_tasks(request.user, data['orgs'], period, data['selected_org']))
    return page(request, 'overview' if detailed else 'overview_home', data)


@login_required
def targets(request):
    data = context(request, 'targets')
    if request.method == 'GET' and data['selected_org']:
        query = request.GET.copy()
        query.pop('org')
        return redirect(f"{reverse('targets')}?{query.urlencode()}")
    from .revenue import can_edit_team, record_revision, snapshot
    action = request.POST.get('action', '')
    scope = request.POST.get('scope', '')
    form = TargetForm(request.POST if request.method == 'POST' and not action else None)
    form.fields['organization'].queryset = data['orgs']
    if action:
        from .revenue import change_revenue
        try:
            if not data['period']:
                raise ValidationError('请先建立经营月份。')
            with transaction.atomic():
                period = Period.objects.select_for_update().get(pk=data['period'].pk)
                open_period(period)
                if action in ['save_revenue', 'add_revenue_department', 'assign_revenue_department']:
                    post_id(request, 'team')
                if action in ['save_revenue_department', 'assign_revenue_department']:
                    post_id(request, 'unit')
                change_revenue(request, data)
            label = {'team': '整体营收目标', 'departments': '部门营收目标'}.get(scope) if action == 'save_revenue' else None
            message = f'{label}已保存并留档。' if label else '已保存并生成新版本，可在下方查看修改人和历史内容。'
            messages.success(request, '部门已添加并留档。' if action == 'add_revenue_department' else message)
            chosen = request.POST.get('team', '')
            if not chosen and request.POST.get('unit', '').isdigit():
                chosen = str(RevenueUnit.objects.get(pk=request.POST['unit']).parent_id or '')
            return redirect(reverse('targets') + data['query'] + (f'&team={chosen}' if chosen else ''))
        except ValidationError as exc:
            messages.error(request, '；'.join(exc.messages))
        except IntegrityError:
            messages.error(request, '部门信息刚被修改，请刷新后核对。')
    elif request.method == 'POST' and data['period'] and data['period'].closed:
        messages.error(request, '该月份已关账，不能修改目标。')
    elif request.method == 'POST' and data['period'] and form.is_valid():
        with transaction.atomic():
            period = Period.objects.select_for_update().get(pk=data['period'].pk)
            open_period(period)
            values = form.cleaned_data
            legacy_unit = RevenueUnit.objects.filter(organization=values['organization']).first() if values['metric'] == 'revenue' else None
            if values['metric'] == 'revenue' and not request.user.is_superuser and (
                    not legacy_unit or not legacy_unit.parent_id or not can_edit_team(request.user, legacy_unit.parent)):
                raise PermissionDenied
            archive_unit = (legacy_unit.parent or legacy_unit) if legacy_unit else None
            previous = snapshot(archive_unit, period) if archive_unit else []
            target, _ = Target.objects.update_or_create(organization=values['organization'], period=period,
                        metric=values['metric'], defaults={'value': values['value'], 'basis': values['basis']})
            if values['metric'] == 'revenue':
                unit, _ = RevenueUnit.objects.get_or_create(organization=values['organization'], defaults={'name': values['organization'].name})
                goal, created = RevenueGoal.objects.get_or_create(unit=unit, period=period)
                if created:
                    parent_goal = RevenueGoal.objects.filter(unit_id=unit.parent_id, period=period).first() if unit.parent_id else None
                    goal.start_date, goal.end_date = (parent_goal or goal).effective_dates
                goal.value, goal.basis = values['value'], values['basis']
                goal.save()
                record_revision(request.user, archive_unit or unit, period, previous)
            Audit.objects.create(user=request.user, action='更新目标', detail={'target': target.pk, 'value': str(target.value), 'basis': target.basis})
        messages.success(request, '目标已保存。留空的目标将继续显示待确定。')
        return redirect(reverse('targets') + data['query'])
    rows = []
    for org in data['orgs'] if data['period'] else []:
        totals = reports.summary([org], data['period'])
        for metric, label in Target.METRICS:
            if metric == 'revenue':
                continue
            target = Target.objects.filter(organization=org, period=data['period'], metric=metric).first()
            actual = totals[{'revenue': 'revenue', 'per_capita': 'per_capita', 'cost_rate': 'cost_rate'}[metric]]
            rows.append(dict(organization=org, metric=metric, label=label, target=target, actual=actual,
                             result=target_result(actual, target.value) if target and metric != 'cost_rate' else None))
    from .models import MetricDefinition, CostCategory, CostItem
    from .revenue import target_groups
    teams, unassigned = target_groups(request.user, data['orgs'], data['period'], bool(data['selected_org']))
    order_cookie = f'revenue_team_order_{request.user.pk}'
    saved_order = list(dict.fromkeys(request.COOKIES.get(order_cookie, '').split(',')))
    positions = {team_id: index for index, team_id in enumerate(saved_order)}
    teams.sort(key=lambda row: positions.get(str(row['unit'].pk), len(positions)))
    chosen = request.GET.get('team') or request.POST.get('team', '')
    if not chosen and request.POST.get('unit', '').isdigit():
        posted_unit = RevenueUnit.objects.filter(pk=request.POST['unit']).first()
        chosen = str(posted_unit.parent_id) if posted_unit and posted_unit.parent_id else ''
    if chosen and (not chosen.isdigit() or not any(str(row['unit'].pk) == chosen for row in teams)):
        if request.method == 'GET' and chosen.isdigit() and RevenueUnit.objects.filter(
                pk=chosen, is_team=True, created_in_staffing=True).exists():
            query = request.GET.copy()
            query.pop('team')
            return redirect(request.path + ('?' + query.urlencode() if query else ''))
        raise BadRequest('团队编号格式错误或团队不存在。')
    selected_team = next((row for row in teams if str(row['unit'].pk) == chosen), teams[0] if teams else None)
    for row in teams + unassigned:
        for item in [row, *row.get('departments', [])]:
            key = f"value_{item['unit'].pk}"
            save_team = action == 'save_revenue' and str(row['unit'].pk) == request.POST.get('team')
            save_department = action == 'save_revenue_department' and str(item['unit'].pk) == request.POST.get('unit')
            submitted_amount = save_department or (save_team and
                (scope != 'team' or item is row) and (scope != 'departments' or item is not row))
            item['input'] = request.POST[key] if submitted_amount and key in request.POST else (item['value'] if item['value'] is not None else '')
            per_capita_key = f"per_capita_{item['unit'].pk}"
            item['per_capita_input'] = request.POST[per_capita_key] if submitted_amount and per_capita_key in request.POST else (item['per_capita_value'] if item['per_capita_value'] is not None else '')
            submitted = save_department or (save_team and scope != 'departments')
            for field in ['start_date', 'end_date']:
                saved = item[field].isoformat() if item[field] else ''
                item[field + '_input'] = request.POST.get(field, saved) if submitted else saved
    form.fields['metric'].choices = [choice for choice in Target.METRICS if choice[0] != 'revenue']
    data.update(revenue_teams=teams, unassigned_revenue=unassigned, revenue_order_cookie=order_cookie,
                team_options=RevenueUnit.objects.filter(is_team=True), selected_revenue_team=selected_team,
                revenue_history=RevenueRevision.objects.filter(team=selected_team['unit'], period=data['period']).select_related('user') if selected_team else [])
    data.update(form=form, rows=rows, metrics=MetricDefinition.objects.all(), categories=CostCategory.objects.all(), cost_items=CostItem.objects.select_related('category').order_by('category_id','code'))
    return page(request, 'targets', data)


@login_required
@require_GET
def headcount(request):
    data = context(request, 'headcount')
    return redirect(reverse('staffing_planning') + data['query'])


@login_required
@require_GET
def staffing_planning(request):
    from .staffing_dashboard import dashboard_context
    from .models import StaffingDepartment
    if not StaffingDepartment.objects.exists() and (request.user.is_superuser or request.user.revenueteamaccess_set.exists()):
        return redirect('directory_registration')
    data = context(request, 'headcount')
    return page(request, 'staffing_dashboard', dashboard_context(request, data))


@login_required
def staffing_measurement(request):
    from django.http import JsonResponse
    from .staffing_measurement import StaffingMeasurementForm, measure_staffing
    if request.method != 'POST':
        return JsonResponse({'error': '请通过编制测算表单提交。'}, status=405)
    form = StaffingMeasurementForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    try:
        result = measure_staffing(request.user, form.cleaned_data)
    except ValidationError as exc:
        return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
    return JsonResponse(result)


@login_required
def staffing_approval(request):
    from django.http import JsonResponse
    from .staffing_approvals import StaffingApprovalForm, save_approval
    if request.method != 'POST':
        return JsonResponse({'error': '请点击核定编制人数进行编辑。'}, status=405)
    form = StaffingApprovalForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    try:
        approval = save_approval(request.user, form.cleaned_data)
    except ValidationError as exc:
        return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
    return JsonResponse({'headcount': approval.headcount})


@login_required
def staffing_request(request):
    from django.http import JsonResponse
    from .staffing_requests import StaffingRequestForm, save_request
    from .staffing_history import request_change
    if request.method != 'POST':
        return JsonResponse({'error': '请通过申请窗口提交。'}, status=405)
    form = StaffingRequestForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    try:
        application = save_request(request.user, form.cleaned_data)
    except ValidationError as exc:
        return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
    return JsonResponse({'id': application.pk, 'status': application.get_status_display(),
                         'change': request_change(application)}, status=201)


@login_required
def staffing_people(request):
    from django.http import JsonResponse
    from .staffing_people import MemberForm, UpdateMemberForm, DepartmentForm, MemberChanged, save_member, add_department
    if request.method != 'POST':
        return JsonResponse({'error': '请通过人员登记窗口提交。'}, status=405)
    action = request.POST.get('action')
    form_type = {'register': MemberForm, 'update': UpdateMemberForm, 'department': DepartmentForm}.get(action)
    if form_type is None:
        return JsonResponse({'error': '未知操作。'}, status=400)
    form = form_type(request.POST)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors}, status=400)
    try:
        if action == 'department':
            department = add_department(request.user, form.cleaned_data)
            result = dict(department=department.pk, division=department.group)
        else:
            member = save_member(request.user, form.cleaned_data, update=action == 'update')
            result = dict(id=member.pk, department=member.roster.department_id,
                          division=member.roster.first_organization or member.roster.department.group)
    except MemberChanged as exc:
        return JsonResponse({'error': '；'.join(exc.messages)}, status=409)
    except ValidationError as exc:
        return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
    label = {'correction': '资料更正已保存。', 'transfer': '人员异动已保存。', 'departure': '离职登记已保存。'}
    messages.success(request, label[form.cleaned_data['change_kind']] if action == 'update'
                     else '部门/小组已添加。' if action == 'department' else '补充登记已保存。')
    return JsonResponse(result, status=200 if action == 'update' else 201)


@login_required
@require_GET
def budgets(request):
    if request.GET.get('view') != 'approved':
        return budget_dashboard(request)
    data = context(request, 'budgets')
    data['budget_approved_view'] = True
    if data['period']:
        data['summary'] = reports.summary(data['orgs'], data['period'])
        data['departments'] = reports.department_rows(data['orgs'], data['period'])
        from .models import BudgetVersion, AnnualEstimate
        data['versions'] = BudgetVersion.objects.filter(budget__plan__organization__in=data['orgs'], budget__plan__period=data['period']).select_related('budget__plan__organization').order_by('-created_at')
        data['annual_estimates'] = AnnualEstimate.objects.filter(organization__in=data['orgs'], year=data['period'].month.year).select_related('organization')
    return page(request, 'budgets', data)


@login_required
@require_GET
def budget_simulation(request):
    query = request.GET.urlencode()
    return redirect(reverse('budgets') + ('?' + query if query else ''))


@login_required
def budget_edit(request):
    from .budget_editor import edit
    return edit(request, context(request, 'budgets'))


@login_required
@require_http_methods(['GET', 'POST'])
def budget_release(request):
    from .budget_release import workspace
    return workspace(request, context(request, 'budgets') | {'budget_release_view': True})


@login_required
def planning_upload(request, kind):
    from . import planning_uploads as uploads
    if kind not in uploads.LABELS:
        raise BadRequest('数据类型无效。')
    if request.method == 'GET' and request.GET.get('month') == 'None':
        query = request.GET.copy()
        query.pop('month')
        return redirect(reverse('planning_upload', args=[kind]) + ('?' + query.urlencode() if query else ''))
    if request.method == 'GET' and kind in ['personnel_budget', 'staffing_inputs', 'staffing_approved'] and not request.GET.get('batch'):
        query = request.GET.urlencode()
        return redirect(reverse('planning_upload', args=['staffing_budget']) + ('?' + query if query else ''))
    bundle_pages = {'headcount': ('staffing_planning', '编制测算'),
                    'budgets': ('budgets', '年度测算预算'), 'imports': ('imports', '数据导入')}
    source = request.GET.get('source', 'imports')
    if source not in bundle_pages:
        source = 'imports'
    section = source if kind == 'staffing_budget' else 'budgets' if kind == 'personnel_budget' else 'targets' if kind == 'revenue_goals' else 'headcount'
    data = context(request, section)
    budget_only = kind == 'staffing_budget' and source == 'budgets'
    data['budget_only'] = budget_only
    batch = None
    batch_id = request.POST.get('batch') if request.POST.get('action') == 'commit' else request.GET.get('batch')
    if batch_id:
        if not batch_id.isdigit():
            raise BadRequest('批次编号格式错误。')
        batches = ImportBatch.objects.filter(kind=kind)
        if not data['shared_test_data']:
            batches = batches.filter(owner=request.user)
        batch = get_object_or_404(batches, pk=batch_id)
        batch_period = get_object_or_404(Period, pk=batch.metadata['period_id'])
        try:
            state = uploads.directory_state(request.user, kind, batch_period, batch.metadata['ids']) if not data['shared_test_data'] else None
            if not data['shared_test_data'] and state != batch.metadata['directory']:
                raise ValidationError('目录已变化。')
        except ValidationError:
            raise PermissionDenied('该批次的授权或业务单元资料已变化，请重新上传。')
        data['period'] = batch_period
    scope = {'month': str(data['period'])} if data['period'] else {}
    if kind == 'staffing_budget':
        route, label = bundle_pages[source]
        if source in ['headcount', 'budgets'] and request.GET.get('division'):
            scope['division'] = request.GET['division']
        return_kind = request.GET.get('return_kind', 'people')
        if return_kind not in importing.LABELS:
            return_kind = 'people'
        back_scope = dict(scope, kind=return_kind) if source == 'imports' else scope
        if source == 'imports':
            label = importing.LABELS[return_kind] + '导入'
        data.update(upload_return_url=reverse(route) + '?' + urlencode(back_scope),
                    upload_return_label=label, upload_source=source,
                    upload_division=scope.get('division', ''))
        scope = dict(scope, source=source)
        if source == 'imports' and 'return_kind' in request.GET:
            scope['return_kind'] = return_kind
            data['upload_return_kind'] = return_kind
    upload_query = '?' + urlencode(scope)
    data['upload_query'] = upload_query
    if request.GET.get('download') == '1':
        if not data['period']:
            raise BadRequest('请先选择已建立的月份。')
        if budget_only:
            from .roster_budget import workbook
            content = workbook(request.user, data['period'], from_roster=request.GET.get('from_roster') == '1')
        else:
            content = uploads.workbook_bytes(request.user, kind, data['period'])
        response = HttpResponse(content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        filename = f'annual-personnel-budget-{data["period"].month.year}' if budget_only else kind
        response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'
        return response
    if request.method == 'POST':
        try:
            if not data['period']:
                raise ValidationError('请先选择已建立的月份。')
            if request.POST.get('action') == 'commit':
                if not batch:
                    raise ValidationError('请选择校验通过的批次。')
                uploads.commit(request.user, batch.pk)
                messages.success(request, '已确认保存，图表将读取保存后的数据。')
                if kind == 'staffing_budget':
                    if source == 'imports':
                        return redirect(reverse('planning_upload', args=[kind]) + upload_query + f'&batch={batch.pk}')
                    return redirect(data['upload_return_url'])
                route = 'budgets' if kind in ['personnel_budget', 'staffing_budget'] else 'targets' if kind == 'revenue_goals' else 'staffing_planning'
                return redirect(reverse(route) + f'?month={data["period"]}')
            upload = request.FILES.get('file')
            if not upload:
                raise ValidationError('请选择Excel文件。')
            version = request.POST.get('version', '').strip()
            if budget_only:
                from .planning_bundle import preview
                batch = preview(request.user, upload, data['period'], version, budget_only=True)
            else:
                batch = uploads.preview(request.user, upload, kind, data['period'], version)
            return redirect(reverse('planning_upload', args=[kind]) + upload_query + f'&batch={batch.pk}')
        except ValidationError as exc:
            messages.error(request, '；'.join(exc.messages))
        except IntegrityError:
            messages.error(request, '业务记录刚被更新，请重新上传；本批次未写入。')
    headers = uploads.HEADERS.get(kind, [])
    rows = batch.metadata.get('preview_rows', []) if batch else []
    sections = []
    if kind == 'staffing_budget' and batch:
        from .planning_bundle import SHEETS, headers as bundle_headers
        for part, title in SHEETS.items():
            if budget_only and part not in batch.metadata['parts']:
                continue
            part_headers = bundle_headers(part)
            records = batch.metadata['parts'].get(part, {}).get('preview_rows', [])
            sections.append({'title': title, 'headers': part_headers,
                'count': len(records), 'rows': [[row.get('组织名称' if key == '业务组' else key, '')
                    for key in part_headers] for row in records]})
    data.update(upload_kind=kind, upload_label=uploads.LABELS[kind], upload_sections=sections,
                upload_batch=batch, upload_headers=headers,
                upload_cells=[[row.get(key, '') for key in headers] for row in rows],
                upload_preview_rows=[{'cells': [row.get(key, '') for key in headers],
                                      'decision': row.get('_decision', '更新目标')} for row in rows],
                upload_new_count=sum(row.get('_decision', '').startswith('新增') for row in rows),
                upload_update_count=sum(row.get('_decision') == '更新目标' for row in rows),
                upload_before=uploads.before_cells(batch) if batch else [],
                upload_history=ImportBatch.objects.filter(kind=kind).filter(
                    **({} if data['shared_test_data'] else {'owner': request.user}))
                    .exclude(metadata__has_key='parent_batch_id').order_by('-pk')[:10])
    return page(request, 'planning_upload', data)


def budget_dashboard(request):
    from .staffing_people import department_directory
    from .budget_dashboard import build_saved_dashboard
    from .planning_uploads import saved_budgets
    from .models import PersonnelBudgetVersion, StaffingDepartment

    data = context(request, 'budgets')
    directory = department_directory(request.user, data['period'], shared=data['shared_test_data'])
    if data['selected_org']:
        ids = set(StaffingDepartment.objects.filter(organization_id=data['selected_org']).values_list('pk', flat=True))
        directory = [row for row in directory if row['id'] in ids]
    divisions = list(dict.fromkeys(row['group'] or '待确认归属' for row in directory))
    division = request.GET.get('division', '')
    if division and division not in divisions:
        raise PermissionDenied('没有该部门的访问权限。')
    if division:
        directory = [row for row in directory if (row['group'] or '待确认归属') == division]
    selected = request.GET.get('department', '')
    if selected and (not selected.isdigit() or int(selected) not in {row['id'] for row in directory}):
        raise PermissionDenied('没有该业务组的访问权限。')
    departments = [row['id'] for row in directory if not selected or str(row['id']) == selected]
    if request.GET.get('download') == '1':
        query = request.GET.copy()
        query['source'] = 'budgets'
        return redirect(reverse('planning_upload', args=['staffing_budget']) + '?' + query.urlencode())
    year = data['period'].month.year if data['period'] else None
    version = request.GET.get('version', '')
    records = saved_budgets(request.user, year, version, period=data['period']) if year else []
    records = [record for record in records if record.department_id in departments]
    dashboard = build_saved_dashboard(records, year, directory)
    rows = [row for record in records for row in record.rows]
    data.update(budget_dashboard=dashboard, budget_rows=rows, budget_year=year,
        budget_total=Decimal(dashboard['total']) / 100, budget_people=dashboard['people'],
        budget_other=Decimal(sum(dashboard['components'][2:])) / 100,
        budget_legacy=any('_existing_base' not in row for row in rows),
        budget_departments=directory, selected_department=selected,
        budget_divisions=divisions, selected_division=division, selected_budget_version=version,
        budget_versions=list(PersonnelBudgetVersion.objects.filter(year=year, department_id__in=departments)
            .order_by('version').values_list('version', flat=True).distinct()) if year else [])
    return render(request, 'workforce/budget_dashboard.html', data)


def parse_upload(upload):
    if upload.size > 5 * 1024 * 1024:
        raise ValidationError('文件不能超过5MB。')
    if upload.name.lower().endswith('.csv'):
        try:
            reader = csv.DictReader(io.StringIO(upload.read().decode('utf-8-sig')))
            if reader.fieldnames != IMPORT_COLUMNS:
                raise ValidationError('表头不正确，请使用下载的标准模板。')
            rows = []
            for row in reader:
                rows.append(row)
                if len(rows) > 5000:
                    raise ValidationError('每批最多5000条明细。')
            return rows
        except UnicodeDecodeError:
            raise ValidationError('CSV请另存为 UTF-8 编码。')
    if upload.name.lower().endswith('.xlsx'):
        try:
            # 限制解压后体积，避免很小的压缩文件占满内存。
            from zipfile import ZipFile
            with ZipFile(upload) as archive:
                if sum(info.file_size for info in archive.infolist()) > 30 * 1024 * 1024:
                    raise ValidationError('工作簿解压后过大，请拆分导入。')
            upload.seek(0)
            book = load_workbook(upload, read_only=True, data_only=False)
            try:
                sheet = book.active
                iterator = sheet.iter_rows(values_only=True)
                if list(next(iterator, ())) != IMPORT_COLUMNS:
                    raise ValidationError('表头不正确，请使用标准模板。')
                rows = []
                for values in iterator:
                    if not any(v is not None for v in values):
                        continue
                    if any(isinstance(v, str) and v.startswith('=') for v in values):
                        raise ValidationError('导入不接受公式，请粘贴为数值后重试。')
                    rows.append(dict(zip(IMPORT_COLUMNS, [str(v) if v is not None else '' for v in values])))
                    if len(rows) > 5000:
                        raise ValidationError('每批最多5000条明细。')
                return rows
            finally:
                book.close()
        except (BadZipFile, KeyError, OSError, ValueError):
            raise ValidationError('无法读取工作簿，请使用有效的xlsx文件。')
    raise ValidationError('仅支持 .csv 和 .xlsx 文件。')


def authorized_batch(request, batch_id):
    batches = ImportBatch.objects.exclude(kind__in=['employee_export', 'employee_upload', 'staffing_directory', 'staffing_members'])
    if request.method in {'GET', 'HEAD'} and shared_test_data(request.user):
        return get_object_or_404(batches, pk=batch_id)
    batch = get_object_or_404(batches, pk=batch_id, owner=request.user)
    if batch.kind == 'legacy':
        for row in batch.rows:
            if not organizations(request.user, True).filter(code=row.get('org_code')).exists():
                raise PermissionDenied('该预览包含无权查看的组织。')
    else:
        try:
            importing.check_batch_scope(request.user, batch)
        except ValidationError:
            raise PermissionDenied('该预览包含无权查看的组织或资料已变化，请重新上传。')
    return batch


@login_required
def imports(request):
    kind = request.POST.get('kind') or request.GET.get('kind', 'cost')
    batch_id = request.GET.get('batch')
    if batch_id:
        if not batch_id.isdigit():
            raise BadRequest('批次编号格式错误')
        selected_batch = authorized_batch(request,int(batch_id))
        kind = selected_batch.kind
    if request.method == 'POST' and request.POST.get('action') == 'commit':
        batch = authorized_batch(request, post_id(request,'batch'))
        kind = batch.kind
    if kind not in importing.TEMPLATES and kind != 'legacy':
        raise BadRequest('数据类型无效')
    if kind == 'annual':
        if request.method == 'POST':
            return HttpResponse('旧年度参考已停用，请通过编制与年度预算导入。', status=405)
        if not batch_id:
            query = request.GET.copy()
            query.pop('kind', None)
            return redirect(reverse('planning_upload', args=['staffing_budget']) + '?' + query.urlencode())
    data = context(request, 'imports', salary=kind in ['cost','legacy','budget','annual'])
    data.update(kind=kind, import_types={key: value for key, value in importing.LABELS.items() if key != 'annual'},
                import_label=importing.LABELS.get(kind, '旧版成本来源'))
    if request.method == 'POST':
        try:
            if request.POST.get('action') == 'commit':
                count = commit_import(request.user,batch.pk)
                if count:
                    messages.success(request, f'提交完成，写入{count}条记录。重复数据已跳过，更正保留历史。')
                else:
                    messages.info(request, '本次未写入记录，数据没有变化。重复数据已跳过。')
                return redirect(reverse('imports')+data['query']+f'&kind={kind}&batch={batch.pk}')
            upload = request.FILES.get('file')
            if not upload:
                raise ValidationError('请先选择文件。')
            if 'kind' not in request.POST or kind == 'legacy':
                result = preview_import(request.user,parse_upload(upload),upload.name)
            else:
                result = importing.preview_workbook(request.user,upload,kind,data['period'],request.POST.get('version','V1.0'))
            return redirect(reverse('imports')+data['query']+f'&kind={kind}&batch={result["batch_id"]}')
        except ValidationError as exc:
            messages.error(request,'；'.join(exc.messages))
        except IntegrityError:
            messages.error(request,'业务记录刚被其他操作更新，请重新预览；本批次未写入。')
    batch_id = request.GET.get('batch')
    if batch_id:
        if not batch_id.isdigit():
            raise BadRequest('批次编号格式错误')
        batch = authorized_batch(request,int(batch_id))
        if batch.kind == 'legacy':
            from .services import validate_rows
            preview_owner = batch.owner if data['shared_test_data'] else request.user
            clean, errors, duplicates = validate_rows(preview_owner,batch.rows) if not batch.committed else ([],batch.errors,0)
            stats = dict(valid=len(clean),errors=errors,duplicates=duplicates,updates=0,total=sum((r[0]['amount'] for r in clean),Decimal(0)))
            headers = IMPORT_COLUMNS
        else:
            stats = dict(batch.metadata,errors=importing.batch_errors(request.user, batch))
            headers = importing.TEMPLATES[batch.kind][1]
            if batch.kind == 'cost' and any(row.get(cost_workbooks.OCCURRENCE_COLUMN) for row in batch.rows):
                headers = [*headers, cost_workbooks.OCCURRENCE_COLUMN]
        data.update(stats,batch=batch,kind=batch.kind,preview_headers=headers,
                    preview_rows=[dict(row=row.get('_row',index),sheet=row.get('_sheet','CSV'),cells=[row.get(h,'') for h in headers], decision=batch.metadata.get('decisions',{}).get(cost_workbooks.row_key(row,index),{})) for index,row in enumerate(batch.rows[:30],2) if not row.get('_summary_only')])
        data['no_cost_changes'] = (batch.kind == 'cost' and not data['errors'] and
            batch.metadata.get('valid') is not None and batch.metadata.get('valid') == batch.metadata.get('duplicates'))
        if batch.committed and batch.kind == 'cost':
            data['ignored_summaries'] = importing.cost_summary_errors(request.user, batch.rows, as_of=batch.created_at)
    batches = ImportBatch.objects.filter(kind__in=[*importing.TEMPLATES, 'legacy'])
    if not data['shared_test_data']:
        batches = batches.filter(owner=request.user)
    if not data['can_salary']:
        batches = batches.filter(kind__in=['people','headcount'])
    data['batches'] = list(batches.order_by('-pk')[:10])
    for record in data['batches']:
        record.no_cost_changes = (record.kind == 'cost' and not record.errors and
            record.metadata.get('valid') is not None and record.metadata.get('valid') == record.metadata.get('duplicates'))
    return page(request,'imports',data)


@login_required
def import_errors(request, pk):
    batch = authorized_batch(request,pk)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="import-{batch.pk}-errors.csv"'
    response.write('\ufeff')
    writer = csv.writer(response)
    writer.writerow(['工作表','原文件行号','错误与处理建议'])
    for error in importing.batch_errors(request.user, batch):
        writer.writerow([csv_safe(error.get('sheet','CSV')),error['row'],csv_safe(error['message'])])
    return response


@login_required
def import_template(request):
    kind = request.GET.get('kind','cost')
    if kind == 'annual':
        query = request.GET.copy()
        query.pop('kind', None)
        query['download'] = '1'
        return redirect(reverse('planning_upload', args=['staffing_budget']) + '?' + query.urlencode())
    if kind == 'legacy':
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="legacy-cost.csv"'
        response.write('\ufeff')
        csv.writer(response).writerow(IMPORT_COLUMNS)
        return response
    if kind not in importing.TEMPLATES:
        raise BadRequest('无效模板类型')
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from .workbook_styles import add_fill_instructions, mark_columns, mark_reference_sheet
    book = Workbook()
    guide = book.active
    guide.title = '使用说明'
    for row in [
        ['HECI Team · '+importing.LABELS[kind]],
        ['先建立组织与经营月份，再依次导入人员、编制、批准月度预算、成本。'],
        ['期间填YYYY-MM，组织编码和工号须与基础资料一致。'],
        ['编制：生效需填写备注中的批准依据；同一版本不可改写。'],
        ['人员：月初/月末在册须按指标口径填是或否；不含待离职、外包。计入编制单独填写。'],
        ['成本：同期间+组织+工号+科目重报替换余额，系统保留原记录及更正差额；不是叠加。'],
        ['年度参考：按页面所选月份的年份保存，不转成批准月度预算。费率用小数，如0.285。'],
        ['对应科目编码与名称可在“目标与标准”的成本科目字典中查询。'],
    ]:
        guide.append(row)
    add_fill_instructions(guide)
    guide.append(['「组织目录」和「科目目录」（如有）由系统生成，仅供核对，无需填写。'])
    guide.column_dimensions['A'].width = 110
    sheet_name,headers = importing.TEMPLATES[kind]
    cost_rows = []
    if kind == 'cost':
        scope = context(request, 'imports', salary=True)
        headers, cost_rows = cost_workbooks.template_data(scope['orgs'], scope['period'])
        guide.append(['本表带出所选月份和组织的已有余额。同一人员、部门、发生日期的费用横向填写。'])
        guide.append(['发生日期填 YYYY-MM-DD，留空按月。每个工号和科目在同一归属月内须统一按日或按月，重报替换对应余额。'])
        guide.append(['空白费用单元格表示不修改；填0表示清零；合计列仅供核对，导入时重新计算。'])
        guide.append(['调减或更改共享费用须填写备注依据；无需填写科目编码或是否分摊。可按科目目录增加费用列。'])
        guide.append(['单位社保、个人社保、单位公积金、个人公积金分别填写；工资按应发税前口径。个人缴纳部分仅核对，不额外计入企业成本。'])
        guide.append(['企业养老、医疗等社保分项统一合并至单位社保总额；历史分项可在全部明细查看，不再单独上传。'])
        guide.append(['本表企业成本合计不含另行登记的补充费用。完整成本请在系统“成本明细”查看。'])
        guide.append(['工资表外的单笔支出请在系统“补充费用”录入，或使用该入口的费用编辑表批量上传；已登记的费用请修改原单，勿重复填写。'])
    if kind == 'headcount':
        headers = ['版本号','期间','组织编码','组织名称','岗位编码','岗位名称','职级','编制数','在编数','缺口','编制达成率','测算方法','状态','备注']
    sheet = book.create_sheet(sheet_name)
    sheet.append(headers)
    if kind == 'cost':
        from openpyxl.utils import get_column_letter
        for values in cost_rows:
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
            total_column = headers.index('本表企业成本合计 / 元') + 1
            first_cost = len(cost_workbooks.IDENTITY) + 2
            company_cells = [f'{get_column_letter(index + 1)}{sheet.max_row}' for index, name in enumerate(headers)
                if first_cost <= index + 1 < total_column and name not in cost_workbooks.PERSONAL]
            sheet.cell(sheet.max_row, total_column, '=SUM(' + ','.join(company_cells) + ')')
            for column in range(first_cost, total_column + 1):
                sheet.cell(sheet.max_row, column).number_format = '#,##0.00'
        book.active = book.index(sheet)
        sheet.auto_filter.ref = sheet.dimensions
        dictionary = book.create_sheet('科目目录')
        dictionary.append(['科目名称（费用列表头）', '科目编码', '类型'])
        for item in CostItem.objects.select_related('category').order_by('code'):
            if item.company_borne and item.category.code == '2' and item.code != '2-00':
                continue
            dictionary.append([item.name, item.code, ('直接人工' if item.category.direct else '共享分摊')
                if item.company_borne else '个人缴纳（不另计企业成本）'])
            for cell in dictionary[dictionary.max_row]:
                cell.data_type = 's'
        for column in ['A', 'B', 'C']:
            dictionary.column_dimensions[column].width = 30
        mark_reference_sheet(dictionary)
    if kind == 'people':
        scope = context(request,'imports')
        snapshots = Assignment.objects.filter(period=scope['period'],organization__in=scope['orgs']).select_related('employee','organization').order_by('organization__code','employee__number')
        flag = lambda value: '' if value is None else '是' if value else '否'
        for snapshot in snapshots:
            values = [str(snapshot.period),snapshot.organization.code,snapshot.employee.number,snapshot.employee.name,snapshot.position,snapshot.grade,flag(snapshot.at_start),flag(snapshot.at_end),flag(snapshot.in_headcount),snapshot.on_duty_days,snapshot.required_days]
            sheet.append(values)
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value,str) and cell.value.startswith('='):
                    cell.data_type = 's'
    sheet.freeze_panes = 'F2' if kind == 'cost' else 'A2'
    for cell in sheet[1]:
        cell.font = Font(color='FFFFFF',bold=True)
        cell.fill = PatternFill('solid',fgColor='247D82')
        sheet.column_dimensions[cell.column_letter].width = 22
    if kind == 'cost':
        sheet.sheet_view.zoomScale = 80
        sheet.row_dimensions[1].height = 26
        widths = {'期间': 12, '组织编码': 14, '组织名称': 22, '工号': 16, '姓名': 12,
                  '数据来源': 20, '批次号': 22, '备注': 30}
        for cell in sheet[1]:
            sheet.column_dimensions[cell.column_letter].width = widths.get(cell.value, 16)
    directory = book.create_sheet('组织目录')
    directory.append(['组织编码', '组织名称', '团队', '部门/事业部', '业务组'])
    from .models import StaffingDepartment
    business_groups = {row.organization_id: row for row in StaffingDepartment.objects.select_related('team')}
    for org in organizations(request.user, salary=kind in ['cost', 'budget', 'annual']).order_by('code'):
        group = business_groups.get(org.pk)
        directory.append([org.code, org.name, group.team.name if group and group.team else '',
                          group.group if group else '', group.name if group else ''])
        for cell in directory[directory.max_row]:
            if isinstance(cell.value, str) and cell.value.startswith('='):
                cell.data_type = 's'
    directory.freeze_panes = 'A2'
    for cell in directory[1]:
        cell.font = Font(color='FFFFFF', bold=True)
        cell.fill = PatternFill('solid', fgColor='247D82')
        directory.column_dimensions[cell.column_letter].width = 26
    if kind == 'cost':
        mark_columns(sheet, reference=['本表企业成本合计 / 元'], prefilled=cost_workbooks.IDENTITY)
    elif kind == 'people':
        mark_columns(sheet, prefilled=['期间', '组织编码', '工号', '姓名'])
    elif kind == 'headcount':
        mark_columns(sheet, reference=['在编数', '缺口', '编制达成率'])
    else:
        mark_columns(sheet, reference=['年度薪酬预算', '年度合计'] if kind == 'annual' else [])
    mark_reference_sheet(directory)
    output = io.BytesIO()
    book.save(output)
    response = HttpResponse(output.getvalue(),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{kind}-template.xlsx"'
    return response


def scoped_lines(data):
    return CostLine.objects.filter(organization__in=data['orgs'], period=data['period']).select_related('employee', 'organization', 'batch', 'expense').order_by('organization__name', 'employee__number', 'pk')


@login_required
def costs(request):
    data = context(request, 'costs', salary=True)
    if request.GET.get('view') != 'details':
        populate_period_analysis(request, data, allow_dates=True)
        if data['time_windows']:
            start, end = data['time_form'].cleaned_data['window']
            by_date = data['date_report']
            departments = reports.period_department_rows(data['orgs'], start, end, by_date=by_date)
            prior = data['time_windows'][1]
            previous_departments = (reports.period_department_rows(data['orgs'], prior['start'], prior['end'], by_date=by_date)
                if by_date or prior['rows'] else [])
            reports.compare_department_periods(departments, previous_departments, by_date=by_date)
            data['period_departments'] = departments
            data['period_has_notes'] = any(row['missing'] or row['average'] == 0 or row['undated']
                or (by_date and (row['prior_undated'] or row['prior_missing'])) for row in departments)
            data['show_yoy'] = any(metric['previous'] is not None
                for row in departments for metric in row['comparison'].values())
            yoy_rates = [{field: metric['rate'] for field, metric in row['comparison'].items()} for row in departments]
            if any(rate is not None for row in yoy_rates for rate in row.values()):
                data['department_yoy_chart'] = yoy_rates
            if any(row['revenue'] is not None or row['cost'] is not None for row in departments):
                data['department_chart'] = [dict(label=row['organization'].name, revenue=row['revenue'],
                    cost=row['cost'], per_capita=row['per_capita'], per_cost=row['per_cost']) for row in departments]
            data['cost_monthly_windows'] = [window for window in data['time_windows'] if any(
                row['has_costs'] or any(row[key] is not None for key in ('average', 'budget', 'revenue'))
                for row in window['rows'])]
            if by_date:
                data['date_prior_has_data'] = any(row['revenue'] is not None or row['cost'] is not None
                    for row in previous_departments)
        if data['time_form']['mode'].value() != 'month' or data['time_form'].errors:
            data['cost_period_report'] = True
            return page(request, 'costs', data)
    if data['period']:
        comparison_orgs = data['orgs']
        if request.GET.get('view') == 'details':
            comparison_orgs = comparison_orgs.filter(pk__in=organizations(request.user, salary=True))
        data['budget_comparison'] = reports.personnel_budget_comparison(
            request.user, comparison_orgs, data['period'], request.GET.get('budget_version', ''))
        data['cost_charts'] = reports.personnel_cost_charts(comparison_orgs, data['period'], data['budget_comparison'])
        if request.GET.get('budget_version'):
            data['query'] += '&' + urlencode({'budget_version': request.GET['budget_version']})
        lines = scoped_lines(data)
        item = request.GET.get('item', '')
        kind = request.GET.get('kind', '')
        if item:
            lines = lines.filter(item=item)
        if kind:
            lines = lines.filter(kind=kind)
        keyword = request.GET.get('q', '').strip()
        if keyword:
            from django.db.models import Q
            lines = lines.filter(Q(employee__name__icontains=keyword) | Q(employee__number__icontains=keyword) |
                Q(source_id__icontains=keyword) | Q(source_document__icontains=keyword) | Q(note__icontains=keyword))
        from django.core.paginator import Paginator
        if request.GET.get('view') == 'details':
            allowed = organizations(request.user, salary=True)
            if not allowed.exists():
                raise PermissionDenied('你没有薪酬明细权限。')
            data.update(detail_lines=Paginator(lines.filter(organization__in=allowed), 50).get_page(request.GET.get('page')),
                keyword=keyword, item=item, kind=kind, details_view=True,
                summary=reports.summary(data['orgs'].filter(pk__in=allowed), data['period']))
            Audit.objects.create(user=request.user, action='查看全部成本明细', detail={'period': str(data['period'])})
            return page(request, 'costs', data)
        people = {}
        items = set()
        totals = lines.values('employee_id', 'employee__name', 'employee__number',
                              'organization_id', 'organization__name', 'item').annotate(amount=Sum('amount'))
        for line in totals.order_by('organization__name', 'employee__number', 'employee_id', 'item'):
            key = ('person', line['employee_id']) if line['employee_id'] else ('unallocated', line['organization_id'])
            row = people.setdefault(key, dict(employee_id=line['employee_id'], name=line['employee__name'],
                number=line['employee__number'], organizations=[], amounts={}, total=Decimal('0')))
            if line['organization__name'] not in row['organizations']:
                row['organizations'].append(line['organization__name'])
            row['amounts'][line['item']] = row['amounts'].get(line['item'], Decimal('0')) + line['amount']
            row['total'] += line['amount']
            items.add(line['item'])
        columns = [name for name in ITEMS if name in items] + sorted(items.difference(ITEMS))
        for row in people.values():
            row['cells'] = [row['amounts'].get(name) for name in columns]
        data.update(lines=Paginator(list(people.values()), 50).get_page(request.GET.get('page')),
                    cost_columns=columns, column_count=len(columns) + 4, keyword=keyword, item=item, kind=kind,
                    summary=reports.summary(data['orgs'], data['period']))
    return page(request, 'costs', data)


@login_required
def person(request, pk):
    data = context(request, 'costs', salary=True)
    assignment = Assignment.objects.select_related('employee', 'organization').filter(employee_id=pk,
                                  period=data['period'], organization__in=data['orgs']).first()
    lines = scoped_lines(data).filter(employee_id=pk)
    allocations = BusinessAllocation.objects.filter(assignment=assignment) if assignment else BusinessAllocation.objects.none()
    if not assignment:
        from .models import StaffingMember
        members = list(StaffingMember.objects.filter(employee_id=pk, roster__period=data['period'],
            roster__department__organization__in=data['orgs']).select_related('employee', 'roster__department__organization'))
        line = lines.first()
        if not members and not line:
            raise Http404('该月份和授权范围内没有该员工的记录。')
        assignment = dict(employee=members[0].employee if members else line.employee,
            organization=' / '.join(dict.fromkeys(member.roster.department.name for member in members)) if members else line.organization,
            position=' / '.join(dict.fromkeys(member.position for member in members)), grade='—', computed_fte=None)
    Audit.objects.create(user=request.user, action='查看人员成本', detail={'employee': pk, 'period': str(data['period'])})
    data.update(assignment=assignment, lines=lines, allocations=allocations,
                total=reports.total(lines), direct=reports.total(lines.filter(kind='direct')), shared=reports.total(lines.filter(kind='shared')))
    from .models import PersonalContribution
    data['personal_contributions'] = PersonalContribution.objects.filter(employee_id=pk, period=data['period'],
        organization__in=data['orgs']).select_related('cost_item', 'organization', 'batch')
    return page(request, 'person', data)


def csv_safe(value):
    value = str(value if value is not None else '')
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r', '\n')) else value


@login_required
def export_costs(request):
    data = context(request, 'costs', salary=True)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="cost-ledger.csv"'
    response.write('\ufeff')
    writer = csv.writer(response)
    writer.writerow(['月份', '组织', '工号', '姓名', '科目', '金额', '类型', '来源系统', '来源ID', '批次', '文件行', '依据', '费用单号', '发生日期'])
    count = 0
    for line in scoped_lines(data).iterator():
        writer.writerow([csv_safe(v) for v in [data['period'], line.organization.name,
                line.employee.number if line.employee else '', line.employee.name if line.employee else '待分摊',
                line.item, line.amount, line.get_kind_display(), line.source_system, line.source_id, line.batch_id, line.source_row, line.note,
                line.source_document, line.expense.occurred_on if line.expense_id else line.occurred_on]])
        count += 1
    Audit.objects.create(user=request.user, action='导出成本明细', detail={'period': str(data['period']), 'rows': count, 'orgs': list(data['orgs'].values_list('pk', flat=True))})
    return response


def populate_period_analysis(request, data, *, allow_dates=False):
    filters = request.GET.copy()
    filters.setdefault('mode', 'month')
    if data['period']:
        filters.setdefault('month', str(data['period']))
    form = TimeAnalysisForm(filters if data['period'] or 'mode' in request.GET or 'month' in request.GET
        else None, initial={'mode': 'month'}, allow_dates=allow_dates)
    windows = []
    by_date = False
    if form.is_valid():
        start, end = form.cleaned_data['window']
        by_date = form.cleaned_data['mode'] == 'dates'
        def last_year(day):
            year = day.year - 1
            return day.replace(year=year, day=min(day.day, monthrange(year, day.month)[1]))

        orgs = list(data['orgs'])
        for title, first, last in (
            ('本期', start, end),
            ('去年同期', last_year(start), last_year(end)),
        ):
            rows = [] if by_date else [dict(period=period, **reports.summary(orgs, period))
                for period in Period.objects.filter(month__range=(first, last))]
            for row in rows:
                row['cost_complete'] = bool(orgs) and row['cost_organizations'] == len(orgs)
            windows.append(dict(title=title, start=first, end=last, rows=rows))
    data.update(time_form=form, time_windows=windows, date_report=by_date,
        org_options=organizations(request.user, salary=True, shared=data['shared_test_data']))


@login_required
def analysis(request):
    data = context(request, 'analysis', salary=True)
    dimension = request.GET.get('dimension', 'organization')
    if dimension not in ['organization', 'time', 'people', 'cost', 'business']:
        return HttpResponseBadRequest('无效的分析维度')
    data['dimension'] = dimension
    if dimension == 'time':
        populate_period_analysis(request, data)
        return page(request, 'analysis', data)
    if data['period']:
        period = data['period']
        if dimension == 'organization':
            from .operating import overview_data
            data['operations'] = overview_data(request.user, data['orgs'], period, filtered=bool(data['selected_org']))
        data['departments'] = reports.department_rows(data['orgs'].filter(staffing_department__isnull=True), period)
        data['business'] = reports.business_rows(data['orgs'], period)
        data['selected_business'] = request.GET.get('business', '')
        data['business_details'] = [dict(detail, business=row['business']) for row in data['business']['rows']
                                    if row['business'] == data['selected_business'] for detail in row['details']]
        lines = scoped_lines(data)
        data['cost_rows'] = lines.values('item', 'kind').annotate(amount=Sum('amount')).order_by('kind', 'item')
        data['people_rows'] = lines.values('employee_id', 'employee__number', 'employee__name', 'organization__name').annotate(amount=Sum('amount')).order_by('-amount')
        data['summary'] = reports.summary(data['orgs'], period)
    return page(request, 'analysis', data)
