from decimal import Decimal, ROUND_CEILING
from datetime import date
from calendar import monthrange

from .models import StaffingWorksheet


def blank_staffing_worksheet(department, period):
    month = period.month if period else date.today().replace(day=1)
    method = department.method
    if method != 'revenue' and any(name in department.name for name in ['生产', '质检', '质量', '仓储', '仓库', '印刷', '验收']):
        method = 'hours'
    return StaffingWorksheet(key=f'dept-{department.pk}', department=department, team=department.team,
        method=method, inputs={'department': department.name}, target_unit=department.revenue_unit,
        target_period=period, start_date=month, end_date=month.replace(day=monthrange(month.year, month.month)[1]),
        is_demo=False, basis='')


def calculate_staffing(method, values):
    parameters = {'revenue': ['revenue', 'per_capita'], 'ratio': ['business_people', 'support_ratio'],
                  'hours': ['work_hours', 'person_hours', 'attendance']}[method]
    raw, equation = None, ''
    ready = all(values.get(name) is not None for name in parameters)
    if ready and method == 'revenue':
        raw = values['revenue'] / values['per_capita']
        equation = f"{values['revenue']:,.2f} 元 ÷ {values['per_capita']:,.2f} 元/人"
    elif ready and method == 'ratio':
        raw = values['business_people'] * values['support_ratio'] / Decimal(100)
        equation = f"{values['business_people']} 人 × {values['support_ratio']}%"
    elif ready and method == 'hours':
        raw = values['work_hours'] / values['person_hours'] / (values['attendance'] / Decimal(100))
        equation = f"{values['work_hours']} 小时 ÷ {values['person_hours']} 小时/人 ÷ {values['attendance']}%"
    suggested = int(raw.to_integral_value(rounding=ROUND_CEILING)) if raw is not None else None
    approved = values.get('approved')
    on_job = values['on_job']
    return dict(raw=raw, suggested=suggested, approved=approved, on_job=on_job,
                vacancies=max(0, approved - on_job) if approved is not None else None,
                over=max(0, on_job - approved) if approved is not None else None,
                adjustment=suggested - approved if suggested is not None and approved is not None else None, equation=equation)

