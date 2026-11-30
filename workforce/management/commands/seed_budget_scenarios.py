import io
import json
from calendar import monthrange
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from openpyxl import load_workbook

from workforce import models as m, planning_uploads as uploads
from workforce.company_scope import company_scope
from workforce.planning_bundle import SHEETS, headers


class Command(BaseCommand):
    help = '在已初始化的模拟公司中，通过统一预算导入生成验算版本和异常样本。'

    def add_arguments(self, parser):
        parser.add_argument('--company', type=int, required=True)
        parser.add_argument('--owner', required=True)
        parser.add_argument('--output', required=True)

    def handle(self, **options):
        if not settings.ALLOW_SAMPLE_SEED or not settings.DEMO_MODE:
            raise CommandError('只允许在启用 ALLOW_SAMPLE_SEED、DEMO_MODE 的模拟环境生成。')
        user = get_user_model().objects.filter(username=options['owner'], is_superuser=True, is_active=True).first()
        if not user:
            raise CommandError('请指定已有启用管理员账号。')
        with company_scope(options['company']), transaction.atomic():
            if not m.ImportBatch.objects.filter(committed=True, metadata__simulation=True).exists():
                raise CommandError('目标公司没有模拟初始化标记，拒绝写入。')
            period = m.Period.objects.filter(closed=False).order_by('-month').first()
            if not period:
                raise CommandError('没有可写入的经营月份。')
            end = period.month.replace(day=monthrange(period.month.year, period.month.month)[1])
            medians = json.loads((Path(__file__).parents[2] / 'data' / 'simulation.json').read_text(encoding='utf-8'))['grades']
            groups = defaultdict(list)
            for member in m.StaffingMember.objects.filter(roster__period=period, left_on__isnull=True).select_related('roster__department'):
                scope = Q(employee_id=member.employee_id) if member.employee_id else Q(member=member)
                terms = m.PersonnelMovement.objects.filter(scope, effective_on__lte=end).first()
                if not terms or terms.new_salary is None or terms.after.get('job_grade') not in medians:
                    raise CommandError(f'成员 {member.pk} 缺少实际薪酬或已配置职级，请先补齐模拟档案。')
                groups[member.roster.department, member.position, terms.after['job_grade']].append(terms.new_salary)
            if len(groups) < 2:
                raise CommandError('至少需要两个完整岗位职级单元。')
            rows, used = [], set()
            first_department = next(iter(groups))[0]
            for (department, position, grade), salaries in groups.items():
                additional = int(department.pk not in used and department != first_department)
                used.add(department.pk)
                rows.append({'业务组编号': str(department.pk), '组织名称': department.name,
                    '岗位名称': position, '职级': grade, '编制数': str(len(salaries) + additional),
                    '现有在编': str(len(salaries)), '在编月实际薪酬合计': str(sum(salaries)),
                    '职级薪酬中位值': str(medians[grade]), '社保公积金费率': '0.22',
                    '福利预算': str(len(salaries) * 2400), '招聘预算': str(additional * 2000)})
            for position, count in [('模拟新增岗位', 1), ('模拟零编制岗位', 0)]:
                rows.append({'业务组编号': str(first_department.pk), '组织名称': first_department.name,
                    '岗位名称': position, '职级': 'P2', '编制数': str(count), '现有在编': '0',
                    '在编月实际薪酬合计': '', '职级薪酬中位值': '8000' if count else '',
                    '社保公积金费率': '0.22', '福利预算': '0', '招聘预算': '0'})
            output = Path(options['output'])
            output.mkdir(parents=True, exist_ok=True)
            template = uploads.workbook_bytes(user, 'staffing_budget', period)
            paths = {str(row['id']): row for row in uploads.department_directory(user, period)}

            def workbook(records):
                book = load_workbook(io.BytesIO(template))
                for title in SHEETS.values():
                    book[title].delete_rows(2, book[title].max_row)
                sheet = book['人员预算']
                for record in records:
                    path = paths[record['业务组编号']]
                    values = dict(record, 团队=path['team'], **{'部门/事业部': path['group'], '业务组': record['组织名称']})
                    sheet.append([values.get(key, '') for key in headers('personnel_budget')])
                stream = io.BytesIO()
                book.save(stream)
                book.close()
                return stream.getvalue()

            report = {'company_id': options['company'], 'month': str(period),
                'note': '全部为虚构模拟数据，使用同一预算导入、校验和版本保存流程。',
                'types': ['仅在编实际薪酬', '在编与新增合并', '仅新增职级中位值', '零编制零预算', '同职级不同实际薪酬', '历史版本'],
                'versions': [], 'totals': {}, 'invalid': []}
            for version in ['模拟统一V1', '模拟统一V2', '模拟统一V2.1']:
                if version == '模拟统一V2':
                    for row in rows:
                        if int(row['编制数']) > int(row['现有在编']):
                            row['职级薪酬中位值'] = str(Decimal(row['职级薪酬中位值']) - 500)
                elif version == '模拟统一V2.1':
                    row = next(row for row in rows if row['业务组编号'] == str(first_department.pk) and Decimal(row['福利预算']) >= 100)
                    row['福利预算'] = str(Decimal(row['福利预算']) - 100)
                    rows[-2]['福利预算'] = '100'
                existing = uploads.saved_budgets(user, period.month.year, version, period=period)
                if not existing:
                    content = workbook(rows)
                    batch = uploads.preview(user, SimpleUploadedFile(f'{version}.xlsx', content), 'staffing_budget', period, version)
                    if batch.errors:
                        raise CommandError('；'.join(batch.errors))
                    uploads.commit(user, batch.pk)
                    existing = uploads.saved_budgets(user, period.month.year, version, period=period)
                content = workbook([row for record in sorted(existing, key=lambda record: record.department_id) for row in record.rows])
                (output / f'{version}.xlsx').write_bytes(content)
                report['versions'].append(version)
                report['totals'][version] = str(sum((Decimal(row['年度合计']) for record in existing for row in record.rows), Decimal(0)))
            mixed = next(row for row in rows if int(row['现有在编']) and int(row['编制数']) > int(row['现有在编']))
            for label, changes in [('缺少在编实际薪酬', {'在编月实际薪酬合计': ''}),
                    ('缺少新增职级中位值', {'职级薪酬中位值': ''}),
                    ('在编人数超过编制', {'编制数': '0'}), ('重复预算单元', {})]:
                invalid = [dict(deepcopy(mixed), **changes)]
                if not changes:
                    invalid.append(dict(mixed))
                content = workbook(invalid)
                (output / f'异常-{label}.xlsx').write_bytes(content)
                batch = uploads.preview(user, SimpleUploadedFile(f'异常-{label}.xlsx', content),
                    'staffing_budget', period, '模拟异常校验')
                if not batch.errors:
                    raise CommandError(f'{label}未被校验拦截。')
                report['invalid'].append({'type': label, 'errors': batch.errors})
            (output / 'scenarios.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'已生成统一预算3个版本、4类异常样本：{output}'))
