from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from workforce.models import (Access, Assignment, Budget, BusinessAllocation, CostLine, Employee,
                              ImportBatch, Organization, Output, Period, Plan, Recruitment, Target)


class Command(BaseCommand):
    help = '在空的演示环境创建独立样例。不会清空或覆盖任何现有业务数据。'

    @transaction.atomic
    def handle(self, **options):
        if not settings.DEMO_MODE:
            raise CommandError('正式环境禁止导入演示数据。')
        if (Organization.objects.filter(staffing_department__isnull=True).exists() or Period.objects.exists()
                or get_user_model().objects.filter(username='hrbp').exists()):
            raise CommandError('数据库非空，已停止。演示初始化不会覆盖已有数据。')
        user = get_user_model().objects.create_user('hrbp', password=None, is_active=False, first_name='HRBP 演示')
        specs = [
            ('EC', '电商运营部', 8, 6, 100000, 96000, 5000),
            ('BD', 'B端销售部', 4, 5, 100000, 110000, 6000),
            ('MK', '品牌营销部', 5, 4, 65000, 60000, 4000),
            ('HR', '人力资源部', 3, 2, 35000, 30000, 2000),
            ('FN', '财务部', 3, 3, 45000, 45000, 3000),
        ]
        month = Period.objects.create(month=date(2026, 10, 1))
        batch = ImportBatch.objects.create(owner=user, filename='演示样例 · 2026-10', committed=True)
        names = ['林晓', '周宁', '陈悦', '许晨', '沈清', '顾言', '徐悦', '郑宁', '李阳', '王雨', '宋远', '许诺', '韩月', '叶青', '林安', '何静', '赵可', '吴明', '刘畅', '唐宁']
        ecom_numbers = ['E10237', 'E10086', 'E10105', 'E10136', 'E10188', 'E10201']
        ecom_totals = [14500, 18200, 16800, 15000, 16500, 15000]
        ecom_shared = [800, 900, 800, 800, 900, 800]
        index = 0
        for code, name, headcount, people, budget, actual, shared in specs:
            org = Organization.objects.create(code=code, name=name)
            Access.objects.create(user=user, organization=org, salary=True)
            plan = Plan.objects.create(organization=org, period=month, position='部门岗位', grade='综合',
                                      headcount=headcount, approved=True, version='2026年度 V1', basis='年度批准编制（演示）')
            Budget.objects.create(plan=plan, amount=budget, version='2026年度预算 V1')
            if code == 'EC':
                Recruitment.objects.create(plan=plan, count=1, remaining=1, reason='年度新增岗位（演示）', created_by=user)
            for metric, _ in Target.METRICS:
                Target.objects.create(organization=org, period=month, metric=metric)
            remaining_actual, remaining_shared = Decimal(actual), Decimal(shared)
            for person_index in range(people):
                amount = Decimal(ecom_totals[person_index]) if code == 'EC' else (remaining_actual if person_index == people - 1 else (Decimal(actual) / people).quantize(Decimal('.01')))
                allocation = Decimal(ecom_shared[person_index]) if code == 'EC' else (remaining_shared if person_index == people - 1 else (Decimal(shared) / people).quantize(Decimal('.01')))
                remaining_actual -= amount
                remaining_shared -= allocation
                number = ecom_numbers[person_index] if code == 'EC' else f'E{20000 + index}'
                employee = Employee.objects.create(number=number, name=names[index])
                assignment = Assignment.objects.create(employee=employee, period=month, organization=org,
                                                       position='部门岗位', grade='综合', average_fte=1, at_start=True, at_end=True, on_duty_days=20, required_days=20)
                direct = amount - allocation
                components = [('基本工资', direct - 2500), ('单位社保', Decimal(1800)), ('单位公积金', Decimal(500)), ('福利', Decimal(200))]
                if index == 0:
                    components = [('基本工资', Decimal(9000)), ('绩效工资', Decimal(2000)), ('单位社保', Decimal(1800)), ('单位公积金', Decimal(700)), ('福利', Decimal(200))]
                for item_index, (item, value) in enumerate(components + [('共享费用', allocation)]):
                    CostLine.objects.create(source_system='DEMO', source_id=f'{number}-{item_index}', period=month,
                            organization=org, employee=employee, item=item, amount=value,
                            kind='shared' if item == '共享费用' else 'direct', note='月度共享费用批准分摊表（演示）' if item == '共享费用' else '',
                            batch=batch, source_row=CostLine.objects.count() + 2)
                if code == 'EC' and person_index == 0:
                    BusinessAllocation.objects.create(assignment=assignment, business='国际站', ratio=Decimal('.6'))
                    BusinessAllocation.objects.create(assignment=assignment, business='独立站', ratio=Decimal('.4'))
                else:
                    business = ('国际站' if person_index in [1, 2] else '独立站') if code == 'EC' else name
                    BusinessAllocation.objects.create(assignment=assignment, business=business, ratio=1)
                index += 1
            revenues = [('国际站', 600000), ('独立站', 360000)] if code == 'EC' else [(name, {'BD': 1500000, 'MK': 540000}.get(code, 0))]
            # 支持部门未采集收入，保持缺失；合计经营收入使用已采集的业务口径。
            if code in ['HR', 'FN']:
                revenues = [(name, 0)]  # 演示按业务口径明确填报支持部门收入为0，正式环境需确认该口径。
            for business, value in revenues:
                Output.objects.create(organization=org, period=month, business=business, revenue=value)
        self.stdout.write(self.style.SUCCESS('演示数据已建立，未创建默认可登录账号。请运行 prepare_account_setup 自行设置账号。'))
