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
