from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction

from workforce.company_scope import company_scope, current_company_id
from workforce.models import Audit, Company, Period, StaffingMember
from workforce.staffing_employees import basic_employee, match_employee


class Command(BaseCommand):
    help = '按身份证号匹配指纹和姓名关联已有员工档案；默认仅预览，--commit 写入关联，不修改历史快照或人数。'

    def add_arguments(self, parser):
        parser.add_argument('--commit', action='store_true')
        parser.add_argument('--basic-profiles', action='store_true', help='为身份明确的花名册成员建立或关联基础档案')
        parser.add_argument('--company', type=int, help='目标公司编号')

    @transaction.atomic
    def handle(self, *args, **options):
        company = Company.objects.get(pk=options['company'] or current_company_id())
        with company_scope(company.pk):
            self.link(options)

    def link(self, options):
        counts = Counter()
        for period in Period.objects.select_for_update().order_by('pk'):
            members = StaffingMember.objects.select_for_update(of=('self',)).filter(
                roster__period=period, employee__isnull=True).select_related('roster').order_by('pk')
            for member in members:
                if options['basic_profiles']:
                    employee, status = basic_employee(member, create=options['commit'])
                else:
                    employee, status = match_employee(member)
                counts[status] += 1
                if options['commit'] and employee:
                    member.employee = employee
                    member.version += 1
                    member.save(update_fields=['employee', 'version'])
                    Audit.objects.create(action='关联编制员工档案', detail=dict(
                        member=member.pk, employee_id=employee.pk, period=period.pk,
                        before={'employee_id': None}, after={'employee_id': employee.pk}))
        for status, count in sorted(counts.items()):
            self.stdout.write(f'{status}：{count} 条')
        matched = counts['可关联'] + counts['可建基础档案'] + counts['已建基础档案']
        pending = sum(counts.values()) - matched
        self.stdout.write(f'已关联 {matched} 条，待核对 {pending} 条。' if options['commit']
                          else f'可关联 {matched} 条，待核对 {pending} 条；仅预览，未写入。')
