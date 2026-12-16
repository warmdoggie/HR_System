"""Maintain one group's annual personnel budget using the same rules as Excel."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import salted_hmac, constant_time_compare

from . import models as m, planning_uploads as uploads
from .roster_budget import INPUTS, digest, group_inputs
from .staffing_people import department_directory


@transaction.atomic
def edit(request, data):
    period = data['period']
    groups = department_directory(request.user, period) if period else []
    selected = request.GET.get('group', '')
    group = next((g for g in groups if str(g['id']) == selected), None)
    if selected and not group:
        raise PermissionDenied('没有该小组的预算维护权限。')
    data.update(groups=groups, group=group, fields=INPUTS)
    if not group:
        return render(request, 'workforce/budget_edit.html', data)

    saving = request.method == 'POST'
    if saving:
        period = m.Period.objects.select_for_update().get(pk=period.pk)
        m.StaffingDepartment.objects.select_for_update().get(pk=group['id'])
    _, quota, actual, _, previous, rows = next(group_inputs(request.user, period, [group]))
    token = salted_hmac('budget-edit', str((period.pk, group, previous.pk if previous else None,
                                            quota, actual, digest(rows)))).hexdigest()
    version = request.POST.get('version', '').strip() if saving else ('' if previous else 'V1')
    initial = [{field: uploads.text(r.get(field)) for field in INPUTS} for r in rows]
    if all(row['岗位名称'] for row in initial):
        initial.append(dict.fromkeys(INPUTS, '') | {'现有在编': '0', '计划招聘人数': '0',
                            '社保公积金费率': '0.285', '福利预算': '0', '招聘预算': '0'})
    display = initial
    data.update(edit_token=token, version=version, previous=previous, quota=quota, actual=actual)
    if saving:
        if not constant_time_compare(request.POST.get('token', ''), token):
            data['error'] = '预算或小组资料已变化，已显示最新数据，请重新核对。'
        else:
            display = [{field: request.POST.get(f'r{i}_{j}', '').strip() for j, field in enumerate(INPUTS)}
                       for i in range(len(initial))]
            raw = []
            try:
                for i, row in enumerate(display):
                    if not initial[i]['岗位名称'] and not any(row.get(k) for k in
                            ('岗位名称', '职级', '在编月实际薪酬合计', '职级薪酬中位值')) and all(
                            row[k] in ('', '0') for k in ('现有在编', '计划招聘人数', '福利预算', '招聘预算')):
                        continue
                    try:
                        people = int(row['现有在编'])
                        hires = int(row['计划招聘人数'] or '0')
                    except ValueError:
                        raise ValidationError(f'第{i+1}行人数须为整数。')
                    if min(people, hires) < 0:
                        raise ValidationError(f'第{i+1}行人数须为非负整数。')
                    raw.append(dict(row, 编制数=str(people + hires), 现有在编=str(people),
                        福利预算=row['福利预算'] or '0', 招聘预算=row['招聘预算'] or '0',
                        业务组编号=selected, 组织名称=group['name'], _sheet='人员预算', _row=i+1))
                if not raw:
                    raise ValidationError('请至少填写一个岗位的预算。')
                metadata, errors = uploads.preview_metadata(request.user, raw, 'personnel_budget', period, version)
                if errors:
                    raise ValidationError(errors)
                with transaction.atomic():
                    batch = m.ImportBatch.objects.create(owner=request.user, kind='personnel_budget',
                        filename='在线维护人员预算', rows=raw, metadata=metadata)
                    uploads.commit(request.user, batch.pk, audit_action='在线维护人员预算')
                messages.success(request, f'{group["name"]}预算已保存为 {version}，年度合计 {metadata["total"]} 元。')
                return redirect(reverse('budgets') + f'?month={period}')
            except ValidationError as exc:
                data['error'] = ' '.join(exc.messages)
    data['rows'] = [[row.get(field, '') for field in INPUTS] for row in display]
    return render(request, 'workforce/budget_edit.html', data)
