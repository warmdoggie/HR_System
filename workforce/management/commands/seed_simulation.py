import json
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from workforce import models as m
from workforce.planning_uploads import calculate_personnel_budget
from workforce.companies import create_company
from workforce.company_scope import company_scope
from workforce.staffing_history import member_state, save_day


NOTE = '虚构模拟数据；薪资及缴费仅为演示假设，不代表实际薪酬或法定标准。'


def money(value):
    return Decimal(value).quantize(Decimal('.01'))


class Command(BaseCommand):
    help = '在空的临时数据库生成样本数据，用于导出及自动化测试，不启动工作台。'

    def add_arguments(self, parser):
        parser.add_argument('--spec', default=str(Path(__file__).parents[2] / 'data' / 'simulation.json'))
        parser.add_argument('--export', help='输出包含完整虚构档案及当前任职薪资的 JSON 文件')
        parser.add_argument('--new-company', help='创建一个新公司空间，并只在其中写入模拟数据')
        parser.add_argument('--owner', help='新公司使用的已有管理员账号名称')

    def handle(self, **options):
        if not getattr(settings, 'ALLOW_SAMPLE_SEED', False) or not settings.DEMO_MODE:
            raise CommandError('仅允许在 ALLOW_SAMPLE_SEED=1、DEMO_MODE=1 的空临时数据库生成样本。')
        spec = json.loads(Path(options['spec']).read_text(encoding='utf-8'))
        departments = spec['departments']
        if (len(departments) < 2 or sum(d['count'] for d in departments) < 20
                or any(d['count'] < 3 or len(d['positions']) < 3 for d in departments)
                or len({d['code'] for d in departments}) != len(departments)):
            raise CommandError('配置需要至少两个部门、每部门至少三人及三个岗位、总人数至少20，部门编码不得重复。')
        month = date.fromisoformat(spec['month'])
        if month.day != 1:
            raise CommandError('月份应为每月1日。')
        with transaction.atomic():
            if options.get('new_company'):
                user = get_user_model().objects.filter(username=options.get('owner'), is_superuser=True, is_active=True).first()
                if not user:
                    raise CommandError('请用 --owner 指定一个已有启用管理员账号。')
                if m.Company.objects.filter(name__iexact=options['new_company'].strip()).exists():
                    raise CommandError('公司名称已存在，已停止；不会重复导入。')
                company = create_company(options['new_company'].strip(), user)
                spec['company'] = company.name
                with company_scope(company.pk):
                    profiles = self.populate(spec, month, user=user)
            else:
                profiles = self.populate_empty_database(spec, month)
        if options.get('export'):
            Path(options['export']).write_text(json.dumps(dict(
                schema_version=1, note=NOTE, configuration=spec, employees=profiles),
                ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'样本数据已生成：{len(profiles)}份档案，{len(departments)}个部门，2个月业务数据。'))

    def populate_empty_database(self, spec, month):
        # 仅允许替换迁移自带的空目录，不允许覆盖用户数据或已初始化模拟库。
        if (m.Period.objects.exists() or m.Employee.objects.exists()
                or get_user_model().objects.exists() or m.ImportBatch.objects.exists()
                or m.StaffingRevision.objects.exists() or m.Audit.objects.exists()
                or m.StaffingWorksheet.objects.filter(version__gt=0).exists()):
            raise CommandError('数据库已有人员、业务或账号，已停止；不会清空或重复导入。')
        m.StaffingWorksheet.objects.all().delete()
        m.StaffingDepartment.objects.all().delete()
        m.RevenueUnit.objects.filter(is_team=False).delete()
        m.RevenueUnit.objects.all().delete()
        m.Organization.objects.all().delete()
        return self.populate(spec, month)

    def populate(self, spec, month, user=None):
        previous = (month - timedelta(days=1)).replace(day=1)
        periods = [m.Period.objects.create(month=value) for value in [previous, month]]
        if user is None:
            user = get_user_model().objects.create_user('hrbp', password=None, is_active=False, first_name='HRBP 演示')
        batch = m.ImportBatch.objects.create(owner=user, filename='独立模拟公司初始化', committed=True,
                                            metadata={'simulation': True, 'company': spec['company']})
        teams, departments = {}, []
        for entry in spec['departments']:
            if entry['team'] not in teams:
                teams[entry['team']] = m.RevenueUnit.objects.create(
                    name=entry['team'], is_team=True, department_targets_enabled=True)
                m.RevenueTeamAccess.objects.create(user=user, team=teams[entry['team']])
            team = teams[entry['team']]
            org = m.Organization.objects.create(code=entry['code'], name=entry['name'])
            unit = (m.RevenueUnit.objects.create(name=entry['name'], parent=team, organization=org)
                    if entry['method'] == 'revenue' else None)
            department = m.StaffingDepartment.objects.create(name=entry['name'], team=team,
                group=entry['team'], method=entry['method'], revenue_unit=unit, organization=org)
            m.Access.objects.create(user=user, organization=org, salary=True)
            departments.append(department)
        rosters = {}
        for period in periods:
            for department in departments:
                rosters[period.pk, department.pk] = m.StaffingRoster.objects.create(
                    department=department, period=period, as_of=period.month, source=NOTE,
                    first_organization=department.group, people_initialized=True)
        total = sum(entry['count'] for entry in spec['departments'])
        profiles, number = [], 0
        surnames = '赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许'
        givens = ['知远', '思宁', '亦辰', '语桐', '景行', '沐晴', '嘉言', '书涵', '安然', '予安']
        for entry, department in zip(spec['departments'], departments):
            for local in range(entry['count']):
                number += 1
                recent, departed = number > total - 4, number in [total - 15, total - 14]
                probation = number > total - 14
                birth = date(1987 + number % 13, number % 12 + 1, number % 25 + 1)
                hired = month if recent else previous
                employee = m.Employee(number=f"{spec['number_prefix']}{number:04}",
                    name=surnames[(number - 1) % 20] + givens[(number - 1) // 20 % 10],
                    birth_date=birth, gender='male' if number % 2 else 'female',
                    phone=f'000{number:08}', email=f'person{number:03}@example.com',
                    work_email=f'staff{number:03}@example.org',
                    address=f'模拟市示例区虚构路{number}号（非真实地址）',
                    employment_type='intern' if number > total - 2 else 'full_time',
                    hire_date=hired, employer=spec['company'],
                    contract_type='intern' if number > total - 2 else 'fixed',
                    contract_start=hired, contract_end=hired.replace(year=hired.year + 3) - timedelta(days=1),
                    probation_end=(month.replace(day=monthrange(month.year, month.month)[1])
                                   if probation else month - timedelta(days=1)),
                    education='master' if number % 5 == 0 else 'college' if number % 4 == 0 else 'bachelor',
                    school='示例大学（虚构）', major=['工商管理', '计算机科学', '财务管理', '市场营销'][number % 4],
                    graduation_date=date(birth.year + (25 if number % 5 == 0 else 22), 6, 30),
                    emergency_name='模拟联系人' + str(number), emergency_relationship='家人',
                    emergency_phone=f'000{number + 1000:08}', notes=NOTE, version=1, updated_at=timezone.now())
                # 99 开头的虚构区划，非真实居民身份；仍走同一校验与指纹流程。
                prefix = f'990000{birth:%Y%m%d}{number:03}'
                weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
                identity = prefix + '10X98765432'[sum(int(d) * w for d, w in zip(prefix, weights)) % 11]
                employee.set_identity_number(identity)
                employee.full_clean()
                employee.save()
                grade = 'M1' if local == 0 else f'P{local % 4 + 1}'
                if number == 4:
                    grade = 'P3'
                salary = money(Decimal(spec['grades'][grade]) + (local % 3 - 1) * 300)
                position = entry['positions'][0 if local == 0 else 1 + local % 2]
                current_department, current_position, current_grade, current_salary = department, position, grade, salary
                for period in periods:
                    if recent and period == periods[0]:
                        continue
                    current = period == periods[1]
                    target = departments[1] if current and number == 2 else department
                    target_position = spec['departments'][1]['positions'][1] if current and number == 2 else position
                    new_grade = 'P4' if current and number == 4 else grade
                    new_salary = (money(spec['grades']['P4']) if current and number == 4 else
                                  salary + (1000 if current and number == 3 else 0))
                    roster = rosters[period.pk, target.pk]
                    member = m.StaffingMember.objects.create(roster=roster, employee=employee,
                        name=employee.name, employee_number=employee.number, position=target_position,
                        business_level=f'L{local % 5}', source_department=department.name,
                        identity_hash=employee.identity_hash, identity_tail=employee.identity_tail,
                        left_on=month.replace(day=16) if current and departed else None, version=1)
                    state = member_state(member)
                    if period.month == hired:
                        arrival_state = dict(state, job_grade=grade, employment_status='probation', left_on=None)
                        m.PersonnelMovement.objects.create(period=period, member=member, employee=employee,
                            kind='arrival', effective_on=hired, to_department=target, after=arrival_state,
                            new_salary=salary, source_key=f'SIM-{number}-arrival', reason='模拟公司入职建档', created_by=user)
                        if recent:
                            application = m.StaffingRequest.objects.create(department=target, period=period,
                                effective_period=period, position=position, count=1, kind='recruitment',
                                status='completed', stage='offer', reason='模拟新增岗位', job_description='岗位交付与日常协作',
                                channel='校园招聘', expected_on=hired, reviewed_by=user, reviewed_at=timezone.now(), created_by=user)
                            hold = m.RecruitmentHold.objects.create(application=application, name=employee.name,
                                expected_on=hired, status='arrived', created_by=user, resolved_by=user, resolved_at=timezone.now())
                            m.RecruitmentArrival.objects.create(application=application, hold=hold,
                                member=member, effective_on=hired, created_by=user)
                    if current and not probation:
                        original = dict(state, department=department.pk, department_name=department.name,
                                        first_organization=department.group, position=position, left_on=None,
                                        job_grade=grade, employment_status='probation')
                        regular = dict(original, employment_status='regular')
                        m.PersonnelMovement.objects.create(period=period, member=member, employee=employee,
                            kind='regularization', effective_on=month, from_department=department,
                            to_department=department, before=original, after=regular, old_salary=salary, new_salary=salary,
                            source_key=f'SIM-{number}-regular', reason='模拟一个月试用期考核通过', created_by=user)
                        kind = {2: 'transfer', 3: 'salary', 4: 'promotion'}.get(number)
                        if departed:
                            kind = 'departure'
                        if kind:
                            after = dict(state, job_grade=new_grade, employment_status='left' if departed else 'regular')
                            m.PersonnelMovement.objects.create(period=period, member=member, employee=employee,
                                kind=kind, effective_on=month.replace(day=16 if departed else 5 if number == 2 else 10),
                                from_department=department, to_department=None if departed else target,
                                before=regular, after=after, old_salary=salary, new_salary=None if departed else new_salary,
                                source_key=f'SIM-{number}-{kind}', reason='模拟审批通过；用于验证跨模块关联', created_by=user)
                    days = 10 if current and departed else 20 if current else 22
                    required = 20 if current else 22
                    assignment = m.Assignment.objects.create(employee=employee, period=period,
                        organization=target.organization, position=target_position, grade=new_grade,
                        at_start=True, at_end=not (current and departed), on_duty_days=days, required_days=required)
                    m.BusinessAllocation.objects.create(assignment=assignment, business=target.name, ratio=1)
                    # 演示按20/22天折算；月内调薪按原薪7天、新薪13天模拟，不冒充实际考勤。
                    pay = money((salary * 7 + new_salary * 13) / 20 if current and number in [3, 4]
                                else new_salary * Decimal(days) / required)
                    components = [('基本工资', money(pay * Decimal('.8'))), ('绩效工资', money(pay * Decimal('.2'))),
                                  ('单位社保', money(pay * Decimal('.15'))), ('单位公积金', money(pay * Decimal('.07'))),
                                  ('福利', money(200 * Decimal(days) / required)), ('共享费用', money(100))]
                    for item_index, (item, amount) in enumerate(components):
                        standard = m.CostItem.objects.filter(name=item).first()
                        m.CostLine.objects.create(source_system='SIMULATION', source_id=f'{period}-{number}-{item_index}',
                            period=period, organization=target.organization, employee=employee, item=item, amount=amount,
                            kind='shared' if item == '共享费用' else 'direct', note=NOTE, batch=batch,
                            source_row=number + 1, cost_item=standard, reported_amount=amount,
                            source_document=f'SIM-{period}', source_kind='模拟月度结算')
                    if current:
                        current_department, current_position, current_grade, current_salary = target, target_position, new_grade, new_salary
                profile = {field.name: getattr(employee, field.name) for field in employee._meta.fields
                           if field.name not in ['id', 'identity_hash', 'identity_tail', 'version', 'updated_at']}
                profile.update(identity_number=identity, team=current_department.group, department=current_department.name,
                    position=current_position, grade=current_grade, business_level=f'L{local % 5}',
                    monthly_salary=current_salary, status='离职' if departed else '试用' if probation else '在职')
                profiles.append(profile)
        self.finish_business(spec, departments, periods, rosters, batch, user)
        from workforce.simulation_data import complete_simulation_data
        complete_simulation_data()
        return profiles

    def finish_business(self, spec, departments, periods, rosters, batch, user):
        for month_index, period in enumerate(periods):
            for entry, department in zip(spec['departments'], departments):
                roster = rosters[period.pk, department.pk]
                members = list(roster.members.filter(left_on__isnull=True))
                positions = Counter(member.position for member in members)
                roster.positions = dict(positions)
                roster.save(update_fields=['positions'])
                # 初始化快照固定于月末或今天，避免将月内离职后的名单冒充月初名单。
                end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
                snapshot_day = min(end, max(period.month, timezone.localdate()))
                roster.as_of = snapshot_day
                roster.save(update_fields=['as_of'])
                save_day(roster, snapshot_day)
                approved_positions = dict(positions)
                approved_positions[entry['positions'][1]] = approved_positions.get(entry['positions'][1], 0) + 1
                headcount = len(members) + 1
                m.StaffingApproval.objects.create(department=department, period=period, headcount=headcount,
                    position_headcounts=approved_positions, basis='模拟库已核定编制；仅在此库生效', is_demo=False)
                inputs = (dict(work_hours=headcount * 160, person_hours=160, attendance=100)
                          if entry['method'] == 'hours' else dict(business_people=100, support_ratio=headcount))
                annual_per_capita = 150000 if entry['method'] == 'revenue' else 0
                revenue = Decimal(entry.get('annual_revenue', (entry['count'] + 1) * annual_per_capita))
                if department.revenue_unit_id:
                    m.RevenueGoal.objects.create(unit=department.revenue_unit, period=period, value=revenue,
                        per_capita_value=annual_per_capita, start_date=date(period.month.year, 1, 1),
                        end_date=date(period.month.year, 12, 31), basis=NOTE)
                if entry['method'] != 'revenue':
                    m.StaffingMeasurement.objects.create(department=department, period=period,
                        method=entry['method'], inputs=inputs, basis=NOTE)
                if period == periods[-1]:
                    m.StaffingWorksheet.objects.create(key=entry['code'].lower(), department=department,
                        team=department.team, method=entry['method'], inputs=inputs,
                        target_unit=department.revenue_unit, target_period=period, start_date=period.month,
                        end_date=end, is_demo=False, basis=NOTE, version=1)
                monthly_revenue = entry.get('monthly_revenue')
                if monthly_revenue is None:
                    actual_revenue = money(revenue / 12 * (Decimal('.92') if month_index == 0 else Decimal('1.04')))
                else:
                    actual_revenue = money(monthly_revenue[month_index])
                m.Output.objects.create(organization=department.organization, period=period,
                                        business=department.name, revenue=actual_revenue)
                monthly_per_capita = Decimal(annual_per_capita) / 12
                if revenue and not annual_per_capita:
                    monthly_per_capita = money(revenue / entry['count'] / 12)
                for metric, value in [('revenue', revenue), ('per_capita', monthly_per_capita),
                                      ('cost_rate', Decimal('.20'))]:
                    m.Target.objects.create(organization=department.organization, period=period,
                                            metric=metric, value=value, basis=NOTE)
                groups = defaultdict(list)
                for assignment in m.Assignment.objects.filter(period=period, organization=department.organization, at_end=True):
                    groups[assignment.position, assignment.grade].append(assignment)
                # 每部门仅预留一个招聘岗位，岗位预算与核定人数一致。
                vacancy = next((key for key in groups if key[0] == entry['positions'][1]), (entry['positions'][1], 'P2'))
                groups[vacancy]
                annual_rows = []
                for (position, grade), assignments in groups.items():
                    count = len(assignments) + int((position, grade) == vacancy)
                    plan = m.Plan.objects.create(organization=department.organization, period=period,
                        position=position, grade=grade, headcount=count, approved=True, version='模拟V1', basis=NOTE)
                    amount = money((Decimal(spec['grades'][grade]) * Decimal('1.22') + 300) * count)
                    budget = m.Budget.objects.create(plan=plan, amount=amount, version='模拟V1', headcount_version='模拟V1')
                    m.PlanVersion.objects.create(plan=plan, version='模拟V1', headcount=count, approved=True,
                        basis=NOTE, method=entry['method'], position_code=entry['code'] + '-' + grade)
                    m.BudgetVersion.objects.create(budget=budget, version='模拟V1', headcount_version='模拟V1', amount=amount, basis=NOTE)
                    actual = sum((m.PersonnelMovement.objects.filter(employee=assignment.employee,
                        effective_on__lte=end).first().new_salary for assignment in assignments), Decimal(0))
                    welfare, recruiting = money(count * 2400), money(2000 if (position, grade) == vacancy else 0)
                    row = calculate_personnel_budget({'业务组编号': str(department.pk), '组织名称': department.name,
                        '预算版本': '模拟V1', '岗位名称': position, '职级': grade,
                        '编制数': str(count), '现有在编': str(len(assignments)),
                        '在编月实际薪酬合计': str(actual), '职级薪酬中位值': str(spec['grades'][grade]),
                        '社保公积金费率': '0.22', '福利预算': str(welfare), '招聘预算': str(recruiting)})
                    annual_rows.append(row)
                if period == periods[-1]:
                    m.PersonnelBudgetVersion.objects.create(department=department, year=period.month.year,
                        version='模拟V1', rows=annual_rows, batch=batch)
        for team in m.RevenueUnit.objects.filter(is_team=True):
            for period in periods:
                values = m.Target.objects.filter(organization__staffing_department__team=team, period=period,
                    metric='revenue').values_list('value', flat=True)
                m.RevenueGoal.objects.create(unit=team, period=period, value=sum(values),
                    start_date=date(period.month.year, 1, 1), end_date=date(period.month.year, 12, 31), basis=NOTE)
        for index, department in enumerate(departments[:3]):
            application = m.StaffingRequest.objects.create(department=department, period=periods[-1],
                effective_period=periods[-1], position=spec['departments'][index]['positions'][1],
                count=1, kind='recruitment', status='approved', stage=['sourcing', 'interview', 'offer'][index],
                reason='模拟业务增长补充人员', job_description='负责本岗位交付、协作与质量改进',
                channel='模拟人才库', expected_on=periods[-1].month.replace(day=28),
                reviewed_by=user, reviewed_at=timezone.now(), created_by=user)
            if index == 2:
                m.RecruitmentHold.objects.create(application=application, name='模拟候选人甲',
                    expected_on=application.expected_on, created_by=user)
