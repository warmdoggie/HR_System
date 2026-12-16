from copy import deepcopy
from decimal import Decimal

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from .forms import StaffingSimulationForm
from .models import Audit, Period, StaffingDepartment, StaffingMeasurement
from .revenue import can_edit_team
from .staffing import calculate_staffing


PARAMETERS = {'revenue': ['revenue', 'per_capita'], 'ratio': ['business_people', 'support_ratio'],
              'hours': ['work_hours', 'person_hours', 'attendance']}


def measurement_details(method, inputs, *, basis='', version='', source=''):
    inputs = {name: str(inputs[name]) if inputs.get(name) is not None else '' for name in PARAMETERS[method]}
    values = {name: Decimal(value) if value != '' else None for name, value in inputs.items()}
    result = calculate_staffing(method, dict(values, on_job=0))
    return dict(method=method, inputs=inputs, basis=basis, version=version, source=source,
                raw=str(result['raw']) if result['raw'] is not None else None,
                suggested=result['suggested'], equation=result['equation'])


class MeasurementInputsForm(forms.Form):
    method = forms.ChoiceField(choices=[('ratio', '比例法'), ('hours', '工时法')])
    action = forms.ChoiceField(choices=[('calculate', '计算'), ('save', '保存测算')])
    basis = forms.CharField(label='测算依据', max_length=2000, required=False)
    version = forms.CharField(max_length=40, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.parameters = PARAMETERS.get(self.data.get('method'), [])
        for name in self.parameters:
            self.fields[name] = deepcopy(StaffingSimulationForm.base_fields[name])
        self.fields['basis'].required = self.data.get('action') == 'save'


class StaffingMeasurementForm(MeasurementInputsForm):
    department = forms.ModelChoiceField(queryset=StaffingDepartment.objects.all())
    period = forms.ModelChoiceField(queryset=Period.objects.all())


@transaction.atomic
def measure_staffing(user, values):
    period = Period.objects.select_for_update().get(pk=values['period'].pk)
    department = StaffingDepartment.objects.select_for_update(of=('self',)).select_related('team').get(pk=values['department'].pk)
    if not (user.is_superuser or department.team_id and can_edit_team(user, department.team)):
        raise PermissionDenied
    if period.closed:
        raise ValidationError('该月份已关账，不能修改编制测算。')
    if not department.is_active:
        raise ValidationError('该部门已停用，不能修改编制测算。')
    if department.revenue_unit_id:
        raise ValidationError('该部门按目标倒推法测算，请在目标与标准模块维护同月目标。')
    inputs = {name: str(values[name]) for name in PARAMETERS[values['method']]}
    result = measurement_details(values['method'], inputs, basis=values['basis'] or '')
    if values['action'] == 'save':
        saved = StaffingMeasurement.objects.filter(department=department, period=period).first()
        version = saved.updated_at.isoformat() if saved else ''
        if values['version'] != version:
            raise ValidationError('测算参数已被其他操作更新，请刷新页面后重新编辑。')
        before = measurement_details(saved.method, saved.inputs, basis=saved.basis) if saved else {}
        saved, _ = StaffingMeasurement.objects.update_or_create(department=department, period=period,
            defaults=dict(method=values['method'], inputs=inputs, basis=before.get('basis', '') if values['basis'] is None else values['basis']))
        result.update(basis=saved.basis, version=saved.updated_at.isoformat(), source='本月已保存')
        Audit.objects.create(user=user, action='保存编制测算', detail=dict(department=department.pk,
            period=period.pk, month=str(period), name=department.name, before=before, after=result))
    return result
