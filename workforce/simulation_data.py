from django.core.exceptions import ValidationError
from django.db import transaction

from . import models as m


@transaction.atomic
def complete_simulation_data():
    batch = m.ImportBatch.objects.filter(committed=True, metadata__simulation=True).order_by('pk').first()
    if not batch or not m.CostLine.objects.filter(source_system='SIMULATION').exists():
        raise ValidationError('当前公司没有模拟数据生成记录，不能执行补齐。')
    source = m.CostLine.objects.filter(source_system='SIMULATION')
    periods = list(m.Period.objects.filter(pk__in=source.values('period_id')))
    created_units = created_goals = created_costs = 0
    for department in m.StaffingDepartment.objects.filter(
            organization_id__in=source.values('organization_id')).select_related('team', 'organization'):
        unit, created = m.RevenueUnit.objects.get_or_create(organization=department.organization,
            defaults={'name': department.name, 'parent': department.team})
        created_units += created
        for period in periods:
            targets = dict(m.Target.objects.filter(organization=department.organization, period=period)
                           .values_list('metric', 'value'))
            team_goal = m.RevenueGoal.objects.filter(unit_id=unit.parent_id, period=period).first()
            start, end = team_goal.effective_dates if team_goal else (None, None)
            per_capita = targets.get('per_capita')
            if per_capita and (start, end) == (period.month.replace(month=1), period.month.replace(month=12, day=31)):
                per_capita *= 12
            _, created = m.RevenueGoal.objects.get_or_create(unit=unit, period=period, defaults={
                'value': targets.get('revenue'), 'per_capita_value': per_capita,
                'start_date': start, 'end_date': end,
                'basis': '按业务组模拟经营数据补齐。'})
            created_goals += created
            if not m.CostLine.objects.filter(organization=department.organization, period=period).exists():
                if m.Assignment.objects.filter(organization=department.organization, period=period).exists():
                    raise ValidationError('有人员归属但无成本，请核对费用，不能自动填零。')
                m.CostLine.objects.create(source_system='SIMULATION', source_id=f'{period}-{department.pk}-zero',
                    period=period, organization=department.organization, item='基本工资', amount=0, kind='direct',
                    note='模拟数据：本月尚无员工入职，人工成本明确为0。', batch=batch, source_row=1,
                    cost_item=m.CostItem.objects.get(name='基本工资'), reported_amount=0,
                    source_document=f'SIM-{period}', source_kind='模拟月度结算')
                created_costs += 1
    return {'目标部门': created_units, '月度目标': created_goals, '零成本记录': created_costs}
