from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac

from . import models as m
from .staffing_people import department_directory


def initial_allocations(period, directory):
    versions = {}
    records = m.PersonnelBudgetVersion.objects.filter(year=period.month.year,
        department_id__in=[g['id'] for g in directory], version__in=('V1', 'V1.0')).order_by('pk')
    for record in records:
        versions[record.department_id] = record
    rows = []
    for group in directory:
        record = versions.get(group['id'])
        amount = sum((Decimal(r['年度合计']) for r in record.rows), Decimal('0.00')) if record else None
        rows.append(dict(group, version=record.version if record else '', source_id=record.pk if record else None,
                         amount=str(amount) if record else None))
    return rows


@transaction.atomic
def workspace(request, data):
    period = data['period']
    can_issue = request.user.has_perm('workforce.add_annualbudgetrelease')
    saving = request.method == 'POST'
    if saving and not can_issue:
        raise PermissionDenied('没有年初预算下达权限。')
    data.update(can_issue=can_issue)
    if not period:
        return render(request, 'workforce/budget_release.html', data)
    if saving:
        # Serialize submissions for the same company, including different archival months.
        m.Company.objects.select_for_update().get(pk=period.company_id)
        period = m.Period.objects.select_for_update().get(pk=period.pk)
    year = period.month.year
    release = m.AnnualBudgetRelease.objects.filter(year=year).select_related('issued_by').first()
    directory = department_directory(request.user, period, company_wide=can_issue)
    ids = {group['id'] for group in directory}
    if release:
        rows = release.rows if can_issue else [r for r in release.rows if r['id'] in ids]
    elif can_issue:
        if saving:
            list(m.StaffingDepartment.objects.select_for_update().filter(pk__in=ids).order_by('pk'))
        rows = initial_allocations(period, directory)
    else:
        rows = []
    total = sum((Decimal(r['amount']) for r in rows if r['amount'] is not None), Decimal('0.00'))
    missing = sum(r['amount'] is None for r in rows)
    token = salted_hmac('annual-budget-release', str((period.company_id, period.pk, rows))).hexdigest()
    basis = request.POST.get('basis', '').strip()
    data.update(year=year, issued=bool(release), rows=rows, total=total, missing=missing,
                token=token, basis=basis, ready=bool(rows and not missing and not period.closed))
    if release and (can_issue or rows):
        data.update(issued_at=release.issued_at, issued_by=release.issued_by.get_username())
        if can_issue:
            data['saved_basis'] = release.basis
    if saving and not release:
        if period.closed:
            data['error'] = '所选归档月份已关账。'
        elif not rows or missing:
            data['error'] = '请先补齐各组的年初预算。'
        elif not constant_time_compare(request.POST.get('token', ''), token):
            data['error'] = '年初预算或小组归属已变化，请重新核对金额后确认。'
        elif not basis or len(basis) > 500:
            data['error'] = '请填写批准依据，最多 500 字。'
        else:
            release = m.AnnualBudgetRelease.objects.create(year=year, rows=rows, total=total, basis=basis,
                                                          issued_by=request.user)
            m.Audit.objects.create(user=request.user, action='下达年初预算',
                                   detail={'release': release.pk, 'year': year, 'total': str(total)})
    if saving and release:
        return redirect(reverse('budget_release') + f'?month={period}')
    return render(request, 'workforce/budget_release.html', data)
