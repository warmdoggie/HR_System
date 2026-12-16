from calendar import monthrange

from django.core.exceptions import ValidationError
from django.db.models import Max
from django.utils import timezone

from .models import Audit, StaffingDepartment, StaffingRequest, StaffingRosterDay


def effective_day(period, value=None):
    end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
    day = value or min(max(timezone.localdate(), period.month), end)
    if day.replace(day=1) != period.month:
        raise ValidationError('生效日期必须在所选月份内。')
    if day > timezone.localdate():
        raise ValidationError('生效日期不能晚于今天。')
    return day


def roster_state(roster):
    return dict(positions=roster.positions, people_initialized=roster.people_initialized,
        people=[dict(id=person.pk, employee_id=person.employee_id, identity_masked=person.identity_masked,
                     name=person.name, employee_number=person.employee_number,
                     position=person.position, level=person.business_level, salary_grade=person.salary_grade,
                     version=person.version)
                for person in roster.members.filter(left_on__isnull=True)])


def save_day(roster, day):
    StaffingRosterDay.objects.update_or_create(roster=roster, day=day, defaults=roster_state(roster))


def prepare_day(roster, day):
    latest = roster.days.order_by('-day').first()
    if latest is None:
        save_day(roster, roster.as_of)
        latest_day = roster.as_of
    else:
        latest_day = latest.day
    if day < latest_day:
        raise ValidationError(f'该部门已有 {latest_day} 的快照，请勿倒序修改历史人员。')


def dated_states(rosters, day):
    states = {}
    for snapshot in StaffingRosterDay.objects.filter(roster__in=rosters, day__lte=day).order_by('day', 'pk'):
        states[snapshot.roster_id] = dict(positions=snapshot.positions, people=snapshot.people,
            people_initialized=snapshot.people_initialized, day=snapshot.day)
    tracked = {row['roster_id']: row['latest'] for row in StaffingRosterDay.objects.filter(
        roster__in=rosters).values('roster_id').annotate(latest=Max('day'))}
    for roster_id, state in states.items():
        state['editable'] = day >= tracked[roster_id]
    for roster in rosters:
        if roster.pk not in tracked and roster.as_of <= day:
            states[roster.pk] = dict(roster_state(roster), day=roster.as_of, editable=True)
    return states


def member_state(member):
    roster = member.roster
    return dict(department=roster.department_id, department_name=roster.department.name,
        first_organization=roster.first_organization or roster.department.group,
        name=member.name, employee_number=member.employee_number, employee_id=member.employee_id,
        identity_masked=member.identity_masked,
        left_on=member.left_on.isoformat() if member.left_on else None,
        position=member.position, business_level=member.business_level, salary_grade=member.salary_grade)


def request_change(application):
    submitted = timezone.localtime(application.created_at)
    return dict(id=f'request-{application.pk}', department_id=application.department_id,
        date=submitted.date().isoformat(), recorded_at=submitted.strftime('%Y-%m-%d %H:%M:%S'),
        actor=application.created_by.get_full_name() or application.created_by.username,
        name=application.position, date_known=True,
        summary=f'{application.get_kind_display()} #{application.pk}：{application.count} 人；申请月份 {application.period}；'
                f'{application.get_status_display()}；原因：{application.reason}')


def change_rows(user, period, day, department_ids):
    from .services import shared_test_data
    rows = {pk: [] for pk in department_ids}
    allowed = set(StaffingDepartment.objects.values_list('pk', flat=True)) if user.is_superuser or shared_test_data(user) else set(
        StaffingDepartment.objects.filter(team__revenueteamaccess__user=user).values_list('pk', flat=True))
    departments = dict(StaffingDepartment.objects.values_list('pk', 'name'))
    records = Audit.objects.filter(action__in=['补充人员登记', '调整编制人员', '增加部门/小组', '调整核定编制', '调整小组归属']).select_related('user').order_by('-created_at', '-pk')
    events = []
    for record in records:
        detail = record.detail
        if record.action == '调整核定编制' and detail.get('period') != (period.pk if period else None):
            continue
        recorded_date = timezone.localtime(record.created_at).date().isoformat()
        event_date = detail.get('effective_on') or recorded_date
        if event_date > day.isoformat() and record.action != '调整核定编制':
            continue
        before, after = detail.get('before', {}), detail.get('after', {})
        ids = {value for value in [before.get('department'), after.get('department'), detail.get('department')] if value}
        if not ids or not ids <= allowed or not ids.intersection(rows):
            continue
        parts = []
        if record.action == '调整核定编制':
            old = before.get('headcount')
            parts.append(f"核定编制（{detail['month']}）：{str(old) + ' 人' if old is not None else '待核定'} → {after['headcount']} 人")
            parts.append('核定依据：' + after['basis'])
        elif record.action == '调整小组归属':
            parts.append(f"调整小组归属：{before['division']} → {after['division']}")
        elif record.action == '增加部门/小组':
            parts.append('新增部门：' + detail.get('name', ''))
        elif not before:
            parts.append('补充登记：' + after.get('department_name', departments.get(after.get('department'), '')))
        elif detail.get('change_kind') == 'departure':
            parts.append(f"离职，自 {after['left_on']} 起不计入在岗")
        else:
            label = {'correction': '资料更正', 'transfer': '人员异动'}.get(detail.get('change_kind'))
            if label:
                parts.append(label)
            for key, label in [('department', '部门'), ('position', '岗位'), ('business_level', '业务等级'), ('salary_grade', '薪酬职级'),
                               ('name', '姓名'), ('employee_number', '工号'), ('identity_masked', '身份证号（脱敏）')]:
                if key not in before or before.get(key) == after.get(key):
                    continue
                old, new = before.get(key) or '未填写', after.get(key) or '未填写'
                if key == 'department':
                    old = before.get('department_name', departments.get(before.get(key), '原部门'))
                    new = after.get('department_name', departments.get(after.get(key), '新部门'))
                parts.append(f'{label}：{old} → {new}')
        if detail.get('reason'):
            parts.append('原因：' + detail['reason'])
        event = dict(id=record.pk, date=event_date, recorded_at=timezone.localtime(record.created_at).strftime('%Y-%m-%d %H:%M:%S'),
            actor=detail.get('actor_name') or (record.user.get_full_name() or record.user.username if record.user else '原账号已删除'),
            name=after.get('name') or before.get('name') or detail.get('name', ''),
            summary='；'.join(parts) or '核对人员资料', date_known=bool(detail.get('effective_on')) or record.action == '调整核定编制')
        events.append((event, ids, record.created_at))
    applications = StaffingRequest.objects.filter(department_id__in=allowed.intersection(rows)).select_related('created_by', 'period')
    for application in applications:
        event = request_change(application)
        if event['date'] <= day.isoformat():
            events.append((event, {application.department_id}, application.created_at))
    for event, ids, _ in sorted(events, key=lambda item: (item[0]['date'], item[2], str(item[0]['id'])), reverse=True):
        for pk in ids.intersection(rows):
            rows[pk].append(event)
    return rows
