from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum

from .models import (Access, Assignment, Audit, CostLine, Employee, ImportBatch,
                     Organization, Period, Plan, Recruitment, RevenueTeamAccess, StaffingDepartment, StaffingMember)


def shared_test_data(user):
    if not settings.SHARED_TEST_DATA or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    from .accounts import application_for
    application = application_for(user)
    return bool(application and application.status == 'approved' and user.has_perm('workforce.access_workspace'))


def organizations(user, salary=False, *, shared=False):
    if user.is_superuser or shared and shared_test_data(user):
        return Organization.objects.all()
    access = Access.objects.filter(user=user)
    if salary:
        access = access.filter(salary=True)
    scope = Q(pk__in=access.values('organization_id'))
    if not salary:
        scope |= Q(pk__in=StaffingDepartment.objects.filter(
            team_id__in=RevenueTeamAccess.objects.filter(user=user).values('team_id')).values('organization_id'))
    return Organization.objects.filter(scope)


def employee_in_organization(employee, organization, period):
    return (Assignment.objects.filter(employee=employee, organization=organization, period=period).exists()
            or StaffingMember.objects.filter(employee=employee, roster__period=period,
                roster__department__organization=organization).exists())


def require_scope(user, org_id, salary=False):
    if not organizations(user, salary).filter(pk=org_id).exists():
        raise PermissionDenied('你没有该组织的访问权限或薪酬明细权限，请联系管理员。')


def capacity(plan):
    on_job = Assignment.objects.filter(period=plan.period, organization=plan.organization,
                         position=plan.position, grade=plan.grade, in_headcount=True).exclude(at_end=False).count()
    reserved = Recruitment.objects.filter(plan=plan, status='reserved').aggregate(total=Sum('remaining'))['total'] or 0
    approved = plan.headcount if plan.approved else 0
    return dict(on_job=on_job, reserved=reserved, approved=approved,
                available=max(0, approved - on_job - reserved), over=max(0, on_job + reserved - approved))


def open_period(period):
    if period.closed:
        raise ValidationError('该月份已关账，不能修改。请联系管理员按关账制度处理。')


@transaction.atomic
def reserve(user, plan_id, count, reason):
    reference = Plan.objects.get(pk=plan_id)
    require_scope(user, reference.organization_id)
    period = Period.objects.select_for_update().get(pk=reference.period_id)
    open_period(period)
    plan = Plan.objects.select_for_update().get(pk=plan_id)
    if not plan.approved:
        raise ValidationError('编制未批准，不能招聘。')
    if count < 1 or count > capacity(plan)['available']:
        raise ValidationError('可招聘名额不足，请先调整并批准编制。')
    if not reason.strip():
        raise ValidationError('请填写招聘依据。')
    request = Recruitment.objects.create(plan=plan, count=count, remaining=count, reason=reason, created_by=user)
    Audit.objects.create(user=user, action='招聘占编', detail={'request': request.pk, 'count': count})
    return request


def locked_request(user, request_id):
    reference = Recruitment.objects.select_related('plan').get(pk=request_id)
    require_scope(user, reference.plan.organization_id)
    period = Period.objects.select_for_update().get(pk=reference.plan.period_id)
    open_period(period)
    Plan.objects.select_for_update().get(pk=reference.plan_id)
    request = Recruitment.objects.select_for_update().select_related('plan').get(pk=request_id)
    if request.status != 'reserved':
        raise ValidationError('该申请已处理，不能重复操作。')
    return request


@transaction.atomic
def cancel(user, request_id):
    request = locked_request(user, request_id)
    request.status, request.remaining = 'cancelled', 0
    request.save(update_fields=['status', 'remaining'])
    Audit.objects.create(user=user, action='取消占编', detail={'request': request.pk})


@transaction.atomic
def onboard(user, request_id, number, name):
    request = locked_request(user, request_id)
    if not number.strip() or not name.strip():
        raise ValidationError('请填写工号和姓名。')
    employee, created = Employee.objects.get_or_create(number=number.strip(), defaults={'name': name.strip()})
    if not created and employee.name != name.strip():
        raise ValidationError('该工号已对应其他姓名。')
    if Assignment.objects.filter(employee=employee, period=request.plan.period).exists():
        raise ValidationError('该员工本月已在岗，不能重复入职。')
    Assignment.objects.create(employee=employee, period=request.plan.period, organization=request.plan.organization,
                              position=request.plan.position, grade=request.plan.grade)
    request.remaining -= 1
    if not request.remaining:
        request.status = 'onboarded'
    request.save(update_fields=['status', 'remaining'])
    Audit.objects.create(user=user, action='入职核销占编', detail={'request': request.pk, 'employee': employee.pk})
    return employee


def target_result(actual, target):
    return actual / target * 100 if actual is not None and target is not None and target != 0 else None


ITEMS = ['基本工资', '绩效工资', '奖金', '单位社保', '单位公积金', '福利', '共享费用']
IMPORT_COLUMNS = ['source_system', 'source_id', 'month', 'org_code', 'employee_no', 'item', 'amount', 'kind', 'note']


def validate_rows(user, rows):
    errors, clean, duplicates, seen = [], [], 0, set()
    for row_no, row in enumerate(rows, 2):
        try:
            row = {key: str(row.get(key, '') or '').strip() for key in IMPORT_COLUMNS}
            if not row['source_system'] or not row['source_id']:
                raise ValidationError('来源系统和来源记录ID不能为空')
            if len(row['source_system']) > 40 or len(row['source_id']) > 100 or len(row['note']) > 300:
                raise ValidationError('来源字段或备注过长')
            key = (row['source_system'], row['source_id'])
            if key in seen:
                raise ValidationError('文件内来源记录ID重复')
            seen.add(key)
            month = datetime.strptime(row['month'], '%Y-%m').date()
            period = Period.objects.filter(month=month).first()
            if not period:
                raise ValidationError('月份尚未建立，请先在基础资料建立月份')
            open_period(period)
            org = Organization.objects.filter(code=row['org_code']).first()
            if not org or not organizations(user, salary=True).filter(pk=org.pk).exists():
                raise ValidationError('组织不存在或没有薪酬明细权限')
            employee = None
            if row['employee_no']:
                employee = Employee.objects.filter(number=row['employee_no']).first()
                if not employee or not employee_in_organization(employee, org, period):
                    raise ValidationError('员工不存在或不属于该月组织快照')
            if row['kind'] not in ['direct', 'shared']:
                raise ValidationError('kind 只能为 direct 或 shared')
            if row['kind'] == 'direct' and not employee:
                raise ValidationError('直接人工必须指定员工')
            if row['item'] not in ITEMS:
                raise ValidationError('科目不在允许范围内')
            amount = Decimal(row['amount'])
            if not amount.is_finite() or abs(amount) >= Decimal('100000000000000') or amount != amount.quantize(Decimal('.01')):
                raise ValidationError('金额须为两位以内小数且在允许范围内')
            if (amount < 0 or row['kind'] == 'shared') and not row['note']:
                raise ValidationError('冲回或共享费用必须填写依据')
            data = dict(source_system=row['source_system'], source_id=row['source_id'], period_id=period.pk,
                        organization_id=org.pk, employee_id=employee.pk if employee else None,
                        item=row['item'], amount=amount, kind=row['kind'], note=row['note'])
            existing = CostLine.objects.filter(source_system=key[0], source_id=key[1]).first()
            if existing:
                if any(getattr(existing, k) != v for k, v in data.items()):
                    raise ValidationError('来源ID已入账且内容不同；请以新ID冲回后更正，保留原始记录')
                duplicates += 1
            clean.append((data, row_no, existing is not None))
        except (ValidationError, ValueError, InvalidOperation) as exc:
            message = '；'.join(exc.messages) if isinstance(exc, ValidationError) else '月份或金额格式错误'
            errors.append({'row': row_no, 'message': message})
    return clean, errors, duplicates


def preview_import(user, rows, filename=''):
    if not rows or len(rows) > 5000:
        raise ValidationError('每批请上传1至5000条明细。')
    clean, errors, duplicates = validate_rows(user, rows)
    batch = ImportBatch.objects.create(owner=user, filename=filename[:200], rows=rows, errors=errors)
    return dict(batch_id=batch.pk, errors=errors, duplicates=duplicates,
                valid=len(clean), total=sum((d['amount'] for d, _, _ in clean), Decimal(0)))


@transaction.atomic
def commit_import(user, batch_id):
    batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
    if batch.owner_id != user.pk:
        raise PermissionDenied('只能提交本人预览的批次。')
    if batch.kind != 'legacy':
        from .importing import commit_native
        return commit_native(user, batch)
    if batch.committed:
        return 0
    # 锁定涉及的月份，预览后关账或另一批提交均需重新校验。
    months = []
    for row in batch.rows:
        try:
            months.append(datetime.strptime(str(row.get('month', '')), '%Y-%m').date())
        except ValueError:
            pass
    list(Period.objects.select_for_update().filter(month__in=months).order_by('pk'))
    clean, errors, _ = validate_rows(user, batch.rows)
    if errors:
        raise ValidationError('本批次存在错误，未写入任何明细。请重新上传修正后的文件。')
    lines = [CostLine(**data, batch=batch, source_row=row_no) for data, row_no, duplicate in clean if not duplicate]
    CostLine.objects.bulk_create(lines)
    batch.committed = True
    batch.save(update_fields=['committed'])
    Audit.objects.create(user=user, action='成本导入', detail={'batch': batch.pk, 'written': len(lines)})
    return len(lines)
