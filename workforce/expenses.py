from collections import defaultdict
from decimal import Decimal, ROUND_DOWN

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.forms import formset_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from . import models as m
from .services import employee_in_organization, open_period, organizations


class ExpenseForm(forms.ModelForm):
    version = forms.IntegerField(widget=forms.HiddenInput, min_value=0, initial=0)

    class Meta:
        model = m.Expense
        fields = ['reference', 'occurred_on', 'organization', 'cost_item', 'amount', 'allocation_mode', 'note']
        widgets = {'occurred_on': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
            'note': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, allowed, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['organization'].queryset = allowed
        self.fields['cost_item'].queryset = m.CostItem.objects.filter(company_borne=True).select_related('category')
        self.fields['cost_item'].label_from_instance = lambda item: f'{item.category.name} · {item.name}'
        self.fields['amount'].min_value = Decimal('0.01')
        self.fields['reference'].help_text = '每笔费用使用唯一单号；重复提交不会增加费用。'
        self.fields['note'].help_text = '填写费用事项；修改或作废时说明依据。'
        if self.instance.pk:
            self.initial['version'] = self.instance.version
            self.fields['reference'].disabled = True
            self.fields['organization'].disabled = True


class ShareForm(forms.Form):
    organization = forms.ModelChoiceField(label='部门', queryset=m.Organization.objects.none())
    employee = forms.ModelChoiceField(label='员工（留空记在部门）', required=False, queryset=m.Employee.objects.none())
    value = forms.DecimalField(label='金额／比例', required=False, min_value=0, max_digits=16, decimal_places=2)

    def __init__(self, *args, allowed, period, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['organization'].queryset = allowed
        employees = m.Employee.objects.filter(Q(assignment__period=period, assignment__organization__in=allowed) |
            Q(staffing_members__roster__period=period, staffing_members__roster__department__organization__in=allowed)).distinct()
        self.fields['employee'].queryset = employees
        self.fields['employee'].label_from_instance = lambda employee: f'{employee.number or "无工号"} · {employee.name}'


ShareForms = formset_factory(ShareForm, extra=1, can_delete=True, max_num=500, validate_max=True, absolute_max=500)


def share_employee_ids(allowed, period):
    if not period:
        return {}
    assignments = m.Assignment.objects.filter(period=period, organization__in=allowed).values_list(
        'organization_id', 'employee_id')
    roster_members = m.StaffingMember.objects.filter(roster__period=period,
        roster__department__organization__in=allowed, employee__isnull=False).values_list(
        'roster__department__organization_id', 'employee_id')
    departments = defaultdict(set)
    for memberships in (assignments, roster_members):
        for organization, employee in memberships:
            departments[organization].add(employee)
    return {organization: [str(employee) for employee in sorted(people)] for organization, people in departments.items()}


def visible_expenses(user):
    allowed = organizations(user, salary=True)
    hidden = m.CostLine.objects.exclude(organization__in=allowed).filter(expense__isnull=False).values('expense_id')
    return m.Expense.objects.filter(organization__in=allowed).exclude(pk__in=hidden)


def allocated_rows(mode, amount, forms, period):
    if mode == 'pending':
        if forms:
            raise ValidationError('暂不分配时请删除分配对象，或选择其他分配方式。')
        return []
    if not forms:
        raise ValidationError('请添加至少一个分配对象。')
    if len(forms) > 500:
        raise ValidationError('每笔费用最多500个分配对象，请拆分费用单。')
    seen, rows = set(), []
    for values in forms:
        org, employee = values['organization'], values['employee']
        key = (org.pk, employee.pk if employee else None)
        if key in seen:
            raise ValidationError('同一部门中的同一分配对象不能重复。')
        seen.add(key)
        if employee and not employee_in_organization(employee, org, period):
            raise ValidationError('分配人员不属于所选月份和部门，请核对月度归属。')
        value = values.get('value') or Decimal('0')
        if mode != 'equal' and value <= 0:
            raise ValidationError('指定金额／比例必须大于0。')
        rows.append(dict(organization=org, employee=employee, value=value))
    if mode == 'percent' and sum(row['value'] for row in rows) != 100:
        raise ValidationError('分配比例必须合计100%。')
    remaining = amount
    for index, row in enumerate(rows):
        if mode == 'amount':
            part = row['value']
        elif index == len(rows) - 1:
            part = remaining
        else:
            part = (amount / len(rows) if mode == 'equal' else amount * row['value'] / 100).quantize(
                Decimal('.01'), rounding=ROUND_DOWN)
        row['amount'] = part
        remaining -= part
    if remaining < 0:
        raise ValidationError('分配金额不能超过费用总额。')
    if any(row['amount'] < Decimal('.01') for row in rows):
        raise ValidationError('每个分配对象须至少分得0.01元，请调整金额、比例或人数。')
    return rows


def snapshot(expense, rows):
    return dict(reference=expense.reference, occurred_on=expense.occurred_on.isoformat(),
        organization=expense.organization_id, cost_item=expense.cost_item_id,
        amount=f'{expense.amount:.2f}', note=expense.note, allocation_mode=expense.allocation_mode,
        shares=[dict(organization=row['organization'].pk, employee=row['employee'].pk if row['employee'] else None,
            value=f'{row["value"]:.2f}', amount=f'{row["amount"]:.2f}') for row in rows])


@transaction.atomic
def save_expense(user, period, values, shares, *, pk=None):
    allowed = set(organizations(user, salary=True).values_list('pk', flat=True))
    # Match the import lock order: organizations, then month.
    list(m.Organization.objects.select_for_update().filter(pk__in=allowed).order_by('pk'))
    period = m.Period.objects.select_for_update().get(pk=period.pk)
    open_period(period)
    expense = get_object_or_404(visible_expenses(user).select_for_update(), pk=pk) if pk else None
    if expense and (expense.voided or expense.version != values['version']):
        raise ValidationError('费用单已修改或作废，请刷新后重新核对。')
    if values['organization'].pk not in allowed or any(row['organization'].pk not in allowed for row in shares):
        raise PermissionDenied('没有相关部门的薪酬权限。')
    if not m.CostItem.objects.filter(pk=values['cost_item'].pk, company_borne=True).exists():
        raise ValidationError('请选择当前公司的企业承担科目。')
    rows = allocated_rows(values['allocation_mode'], values['amount'], shares, period)
    fields = {key: values[key] for key in ExpenseForm.Meta.fields}
    if expense:
        if expense.period_id != period.pk or expense.organization_id != values['organization'].pk:
            raise ValidationError('费用单不能移动月份或原归属部门，请作废后重新登记。')
        for key, value in fields.items():
            setattr(expense, key, value)
        expense.version += 1
    else:
        if m.Expense.objects.filter(reference=values['reference']).exists():
            raise ValidationError('费用单号已存在，请打开原单据修改；本次未新增费用。')
        expense = m.Expense(period=period, created_by=user, **fields)
    try:
        with transaction.atomic():
            expense.save()
    except IntegrityError:
        raise ValidationError('费用单号已被使用，请刷新后核对原单据。')
    post_revision(user, expense, rows)
    return expense


def post_revision(user, expense, rows):
    batch = m.ImportBatch.objects.create(owner=user, kind='expense', committed=True,
        filename=f'{expense.reference} · V{expense.version}', rows=[snapshot(expense, rows)],
        metadata={'expense': expense.pk, 'version': expense.version, 'voided': expense.voided})
    old = expense.lines.values('organization_id', 'employee_id', 'item', 'cost_item_id', 'kind').annotate(total=Sum('amount'))
    line_number = 0

    def post(amount, **fields):
        nonlocal line_number
        if not amount:
            return
        line_number += 1
        m.CostLine.objects.create(expense=expense, period=expense.period, amount=amount,
            source_system='补充费用', source_id=f'{expense.pk}:{expense.version}:{line_number}',
            source_document=expense.reference, source_kind='费用单', batch=batch, source_row=line_number,
            note=expense.note, **fields)

    for old_row in list(old):
        total = old_row.pop('total')
        post(-total, **old_row)
    expense.shares.all().delete()
    if not expense.voided:
        item = expense.cost_item
        common = dict(item=item.name, cost_item=item, kind='direct' if item.category.direct else 'shared')
        for row in rows:
            m.ExpenseShare.objects.create(expense=expense, **row)
            post(row['amount'], organization=row['organization'], employee=row['employee'], **common)
        pending = expense.amount - sum((row['amount'] for row in rows), Decimal('0'))
        post(pending, organization=expense.organization, employee=None, **common)
    m.Audit.objects.create(user=user, action='作废补充费用' if expense.voided else '保存补充费用',
        detail={'expense': expense.pk, 'version': expense.version, 'batch': batch.pk})


@transaction.atomic
def void_expense(user, pk, version, reason):
    allowed = organizations(user, salary=True)
    list(m.Organization.objects.select_for_update().filter(pk__in=allowed.values('pk')).order_by('pk'))
    reference = get_object_or_404(visible_expenses(user), pk=pk)
    period = m.Period.objects.select_for_update().get(pk=reference.period_id)
    open_period(period)
    expense = m.Expense.objects.select_for_update().get(pk=pk)
    if expense.voided or str(expense.version) != str(version):
        raise ValidationError('费用单已修改或作废，请刷新后重新核对。')
    if not reason.strip() or len(reason.strip()) > 300:
        raise ValidationError('请填写1至300字的作废依据。')
    expense.voided, expense.note = True, reason.strip()
    expense.version += 1
    expense.save()
    post_revision(user, expense, [])


@login_required
@require_http_methods(['GET', 'POST'])
def workspace(request, pk=None):
    from .views import context
    allowed = organizations(request.user, salary=True)
    if not allowed.exists():
        raise PermissionDenied('你没有薪酬明细权限。')
    data = context(request, 'costs', salary=True)
    data['orgs'] = data['orgs'].filter(pk__in=allowed)
    data['org_options'] = allowed
    expense = get_object_or_404(visible_expenses(request.user), pk=pk) if pk else None
    if expense:
        data['period'] = expense.period
        data['query'] = f'?month={expense.period}&org={data["selected_org"]}'
    period = data['period']
    form = ExpenseForm(request.POST or None, instance=expense, allowed=allowed,
        initial={} if expense else {'organization': data['selected_org'], 'allocation_mode': 'pending'})
    initial = list(expense.shares.values('organization', 'employee', 'value')) if expense else []
    share_forms = ShareForms(request.POST or None, prefix='shares', initial=initial,
        form_kwargs={'allowed': allowed, 'period': period})
    status = 200
    if request.method == 'POST':
        try:
            if request.POST.get('action') == 'void' and expense:
                void_expense(request.user, expense.pk, request.POST.get('version'), request.POST.get('reason', ''))
            else:
                valid = form.is_valid()
                shares_valid = share_forms.is_valid()
                if not valid or not shares_valid:
                    raise ValidationError('请修正费用信息和分配对象中的错误。')
                if not period:
                    raise ValidationError('请先选择已建立的归属月份。')
                shares = [row.cleaned_data for row in share_forms if row.cleaned_data and not row.cleaned_data.get('DELETE')]
                expense = save_expense(request.user, period, form.cleaned_data, shares, pk=pk)
            messages.success(request, '费用已保存，月度台账和明细已更新。')
            return redirect(reverse('expense_detail', args=[expense.pk]) + f'?month={period}')
        except ValidationError as exc:
            form.add_error(None, exc)
            status = 400
    entries = visible_expenses(request.user).filter(period=period).select_related('cost_item', 'organization', 'created_by')
    if data['selected_org']:
        entries = entries.filter(Q(organization__in=data['orgs']) | Q(lines__organization__in=data['orgs'])).distinct()
    keyword = request.GET.get('q', '').strip()
    if keyword:
        entries = entries.filter(Q(reference__icontains=keyword) | Q(note__icontains=keyword) | Q(cost_item__name__icontains=keyword))
    data.update(expense=expense, expense_form=form, share_forms=share_forms, keyword=keyword,
        entries=Paginator(entries.order_by('-occurred_on', '-pk'), 50).get_page(request.GET.get('page')))
    if expense:
        # Read saved values afresh after an invalid bound ModelForm.
        expense.refresh_from_db()
        data['shares'] = expense.shares.select_related('organization', 'employee')
        data['pending'] = 0 if expense.voided else expense.amount - sum((s.amount for s in data['shares'] if s.employee_id), Decimal('0'))
        data['remainder'] = 0 if expense.voided else expense.amount - sum((s.amount for s in data['shares']), Decimal('0'))
        data['history'] = m.ImportBatch.objects.filter(kind='expense', metadata__expense=expense.pk).select_related('owner').order_by('-pk')
        data['expense_lines'] = expense.lines.select_related('employee', 'organization', 'batch').order_by('-pk')
        m.Audit.objects.create(user=request.user, action='查看补充费用明细', detail={'expense': expense.pk})
    if not expense or not expense.voided:
        data['share_employee_ids'] = share_employee_ids(allowed, period)
    return render(request, 'workforce/expenses.html', data, status=status)
