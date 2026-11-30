from datetime import date

from django.db import migrations


def backfill(apps, schema_editor):
    alias = schema_editor.connection.alias
    Movement = apps.get_model('workforce', 'PersonnelMovement')
    Audit = apps.get_model('workforce', 'Audit')
    Member = apps.get_model('workforce', 'StaffingMember')
    Arrival = apps.get_model('workforce', 'RecruitmentArrival')
    Period = apps.get_model('workforce', 'Period')
    periods = dict(Period.objects.using(alias).values_list('month', 'pk'))
    for audit in Audit.objects.using(alias).filter(action='调整编制人员').order_by('pk').iterator():
        detail = audit.detail
        kind = detail.get('change_kind')
        if kind not in ['transfer', 'departure'] or not detail.get('effective_on'):
            continue
        member = Member.objects.using(alias).filter(pk=detail.get('member')).first()
        if member is None:
            continue
        day = date.fromisoformat(detail['effective_on'])
        before, after = dict(detail.get('before', {})), dict(detail.get('after', {}))
        if not before.get('department') or not after.get('department') or day.replace(day=1) not in periods:
            continue
        before.update(job_grade='', employment_status='')
        after.update(job_grade='', employment_status='left' if kind == 'departure' else '')
        row, created = Movement.objects.using(alias).get_or_create(source_key=f'audit-{audit.pk}', defaults=dict(
            member_id=member.pk, employee_id=member.employee_id, period_id=periods[day.replace(day=1)],
            kind=kind, effective_on=day, from_department_id=before['department'],
            to_department_id=None if kind == 'departure' else after['department'], before=before, after=after,
            reason=detail.get('reason', ''), created_by_id=audit.user_id))
        if created:
            Movement.objects.using(alias).filter(pk=row.pk).update(created_at=audit.created_at)
    for arrival in Arrival.objects.using(alias).select_related('application__department', 'member').iterator():
        if arrival.effective_on.replace(day=1) not in periods:
            continue
        application, member = arrival.application, arrival.member
        evidence = Audit.objects.using(alias).filter(action='招聘到岗登记', detail__member_id=member.pk).order_by('pk').first()
        after = dict(department=application.department_id, department_name=application.department.name,
            name=evidence.detail.get('hold_name') if evidence else '', position=application.position,
            employee_number='', employee_id=member.employee_id, job_grade='', employment_status='')
        registration = Audit.objects.using(alias).filter(action='补充人员登记', detail__member=member.pk,
            detail__effective_on=arrival.effective_on.isoformat()).order_by('pk').first()
        if registration:
            original = registration.detail.get('after', {})
            for key in ['department_name', 'name', 'position', 'employee_number', 'business_level']:
                if key in original:
                    after[key] = original[key]
        if not after['name']:
            after['name'] = '历史人员（姓名待核对）'
        row, created = Movement.objects.using(alias).get_or_create(source_key=f'arrival-{arrival.pk}', defaults=dict(
            member_id=member.pk, employee_id=member.employee_id, period_id=periods[arrival.effective_on.replace(day=1)],
            kind='arrival', effective_on=arrival.effective_on, to_department_id=application.department_id,
            before={}, after=after, reason=f'招聘需求 #{application.pk} 确认到岗', created_by_id=arrival.created_by_id))
        if created:
            Movement.objects.using(alias).filter(pk=row.pk).update(created_at=arrival.created_at)


class Migration(migrations.Migration):
    dependencies = [('workforce', '0039_personnel_movement')]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
