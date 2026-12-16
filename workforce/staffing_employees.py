from django.db import connection
from django.db.models import Q
from django.http import Http404

from .models import Employee, StaffingMember


def match_employee(member):
    if not member.identity_hash:
        return None, '缺少身份证号'
    if StaffingMember.objects.filter(roster__period_id=member.roster.period_id,
            identity_hash=member.identity_hash).exclude(pk=member.pk).exists():
        return None, '当月身份证号重复'
    employee = Employee.objects.filter(identity_hash=member.identity_hash).first()
    if employee is None:
        return None, '尚无对应员工档案'
    if employee.name != member.name:
        return None, '身份证号与姓名不一致'
    return employee, '可关联'


def basic_employee(member, *, user=None, create=True):
    """Resolve within the company. A name alone never joins two records."""
    # Called inside the roster transaction. Serialize concurrent imports across months.
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s, %s)', [1398031942, member.company_id])
    peers = StaffingMember.objects.exclude(pk=member.pk)
    month = peers.filter(roster__period_id=member.roster.period_id)
    keys = Q(pk__in=[])
    if member.identity_hash:
        keys |= Q(identity_hash=member.identity_hash)
    if member.employee_number:
        keys |= Q(number=member.employee_number)
        history = peers.filter(employee_number=member.employee_number)
        if history.exclude(name=member.name).exists() or month.filter(employee_number=member.employee_number).exists():
            return None, '工号待核对'
        if member.identity_hash and history.exclude(identity_hash__in=['', member.identity_hash]).exists():
            return None, '身份待核对'
    if member.identity_hash and month.filter(identity_hash=member.identity_hash).exists():
        return None, '身份待核对'
    matches = list(Employee.objects.filter(keys)[:2])
    if matches:
        employee = matches[0]
        if (len(matches) > 1 or employee.name != member.name or month.filter(employee=employee).exists()
                or (member.identity_hash and employee.identity_hash and member.identity_hash != employee.identity_hash)
                or (member.employee_number and employee.number and member.employee_number != employee.number)):
            return None, '身份待核对'
        if user and not user.is_superuser:
            from .employee_profiles import require_employee_scope
            try:
                require_employee_scope(user, employee, member, member.identity_hash)
            except Http404:
                return None, '身份待核对'
        return employee, '可关联'
    if Employee.objects.filter(name=member.name).exists():
        return None, '同名待核对'
    same_name = peers.filter(name=member.name)
    if member.employee_number:
        same_name = same_name.exclude(employee_number=member.employee_number)
    if same_name.exists():
        return None, '同名待核对'
    if not create:
        return None, '可建基础档案'
    return Employee.objects.create(name=member.name, number=member.employee_number or None,
        identity_hash=member.identity_hash, identity_tail=member.identity_tail), '已建基础档案'
