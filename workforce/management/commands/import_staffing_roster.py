from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
import json
import re

from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError
from django.db import transaction
from openpyxl import load_workbook

from workforce.models import Period, RevenueUnit, StaffingDepartment, StaffingMember, StaffingRoster
from workforce.staffing_employees import match_employee
from workforce.identity import identity_parts


TEAM_BY_ORGANIZATION = {
    '业务客户事业部': '义乌 toB', '渠道运营部': '义乌 toB', '产品项目事业部': '义乌 toB',
    '视觉设计事业部': '义乌 toB', '订单统筹事业部': '义乌 toB', 'B端管理层': '义乌 toB',
    '人事部': '义乌 toB', '财务部': '义乌 toB',
    '渠道运营事业部': '义乌 toC',
    '杭州TK项目部': '杭州', '杭州人事部': '杭州', 'AI数智化事业部': '杭州',
    '公司管理层': None,
}


class Command(BaseCommand):
    help = '按花名册的一级组织、二级部门汇总岗位人数；默认仅预览，--commit 保存当月快照。'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--month', required=True)
        parser.add_argument('--as-of', required=True)
        parser.add_argument('--commit', action='store_true')
        parser.add_argument('--people', action='store_true', help='同时导入姓名、岗位、个人业务等级')
        parser.add_argument('--groups', help='已确认的姓名到小组对应关系 JSON 文件')

    def handle(self, *args, **options):
        try:
            month = date.fromisoformat(options['month'] + '-01')
            as_of = date.fromisoformat(options['as_of'])
        except ValueError as exc:
            raise CommandError('月份使用 YYYY-MM，快照日期使用 YYYY-MM-DD。') from exc
        if as_of.replace(day=1) != month:
            raise CommandError('快照日期必须属于所选月份。')
        period = Period.objects.filter(month=month).first()
        if not period or period.closed:
            raise CommandError('月份尚未建立或已经关账。')
        teams = {row.name: row for row in RevenueUnit.objects.filter(is_team=True)}
        mapping = json.loads(Path(options['groups']).read_text(encoding='utf-8')) if options.get('groups') else {}
        if not isinstance(mapping, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() or len(v) > 80 for k, v in mapping.items()):
            raise CommandError('小组对应关系应为姓名到小组名称的对象。')
        if mapping and not options['people']:
            raise CommandError('分组对应关系需与 --people 一起使用。')
        grouped = defaultdict(Counter)
        members, names, retired = [], set(), set()
        identities, names_without_identity = set(), set()
        excluded = 0
        with Path(options['file']).open('rb') as stream:
            workbook = load_workbook(stream, read_only=True, data_only=True)
            try:
                rows = workbook.active.iter_rows(values_only=True)
                header = {str(value).strip(): index for index, value in enumerate(next(rows)) if value}
                identity_headers = [key for key in ['身份证号', '身份证号码'] if key in header]
                if len(identity_headers) > 1:
                    raise CommandError('身份证号、身份证号码两列请只保留一列，避免来源冲突。')
                required = {'一级组织', '部门', '岗位', '员工状态'}
                if options['people']:
                    required.add('姓名')
                if not required <= header.keys():
                    raise CommandError('花名册缺少列：' + '、'.join(sorted(required - header.keys())))
                for index, row in enumerate(rows, 2):
                    if not any(value is not None and str(value).strip() for value in row):
                        continue
                    values = {key: str(row[column] or '').strip() for key, column in header.items() if key in required}
                    status = values['员工状态']
                    if status in ['待离职', '离职']:
                        excluded += 1
                        continue
                    if status not in ['在职', '试用']:
                        raise CommandError(f'第 {index} 行员工状态无法识别，未导入。')
                    organization, department = values['一级组织'], values['部门']
                    if organization not in TEAM_BY_ORGANIZATION or not department:
                        raise CommandError(f'第 {index} 行组织或部门尚未确认，未导入。')
                    # 共享支持沿用现有目录归属，其他部门按一级组织归属，不能按个人用工来源拆分。
                    team_name = None if department == 'C端仓储部' else TEAM_BY_ORGANIZATION[organization]
                    if team_name and team_name not in teams:
                        raise CommandError(f'尚未建立团队：{team_name}')
                    if options['people']:
                        name = values['姓名']
                        raw_identity = row[header[identity_headers[0]]] if identity_headers else ''
                        try:
                            fingerprint, tail = identity_parts(raw_identity if raw_identity is not None else '')
                        except ValidationError as exc:
                            raise CommandError(f'第 {index} 行：' + '；'.join(exc.messages)) from None
                        if fingerprint and fingerprint in identities:
                            raise CommandError(f'第 {index} 行身份证号重复，请先核对人员身份，未导入。')
                        if not name or name in names and (not fingerprint or name in names_without_identity):
                            raise CommandError(f'第 {index} 行姓名为空或同名人员缺少身份证号，未导入。')
                        if fingerprint:
                            identities.add(fingerprint)
                        else:
                            names_without_identity.add(name)
                        names.add(name)
                        level = re.search(r'L[0-4]$', department) if organization == '业务客户事业部' else None
                        original_department = department
                        if name in mapping and organization != '业务客户事业部':
                            raise CommandError('小组对应关系中有非业务客户事业部人员，请先核对。')
                        if level:
                            retired.add((team_name, department))
                            department = mapping.get(name, '业务客户待分组').strip()
                        elif name in mapping:
                            department = mapping[name].strip()
                        number = str(row[header['工号']] or '').strip() if '工号' in header else ''
                        if any(len(value) > 80 for value in [name, department, values['岗位'], original_department]) or len(number) > 40:
                            raise CommandError(f'第 {index} 行姓名、岗位或部门字段过长，未导入。')
                        members.append(dict(key=(team_name, organization, department), name=name,
                            position=values['岗位'], employee_number=number,
                            identity_hash=fingerprint, identity_tail=tail,
                            business_level=level.group() if level else '', source_department=original_department))
                    grouped[(team_name, organization, department)][values['岗位'] or '岗位待确认'] += 1
            finally:
                workbook.close()
        if not grouped:
            raise CommandError('没有可导入的在职或试用记录。')
        if mapping.keys() - names:
            raise CommandError('部分分组人员未匹配到在职花名册，请先核对姓名，未写入。')
        department_paths = {}
        for team_name, organization, department in grouped:
            key = (team_name, department)
            if key in department_paths and department_paths[key] != organization:
                raise CommandError(f'同团队下部门“{department}”分属多个一级组织，请先确认部门名称，未写入。')
            department_paths[key] = organization
        for (team_name, organization, department), positions in sorted(grouped.items(), key=lambda item: str(item[0])):
            self.stdout.write(f'{team_name or "共享支持"} / {organization} / {department}：{sum(positions.values())} 人，{len(positions)} 个岗位')
        self.stdout.write(f'合计 {sum(sum(positions.values()) for positions in grouped.values())} 人，{len(grouped)} 个部门；未计入待离职/离职 {excluded} 人。')
        if not options['commit']:
            self.stdout.write('仅预览，未写入。')
            return
        with transaction.atomic():
            period = Period.objects.select_for_update().get(pk=period.pk)
            if period.closed:
                raise CommandError('该月份已关账。')
            if StaffingMember.objects.filter(roster__period=period).exists():
                raise CommandError('该月份已有人员明细，请通过补充登记或调整人员更新，避免覆盖已有修改。')
            from workforce.models import StaffingRosterDay
            if StaffingRosterDay.objects.filter(roster__period=period).exclude(day=as_of).exists():
                raise CommandError('该月份已有其他日期的人员快照，不能覆盖历史；请通过人员登记或调整继续更新。')
            StaffingRoster.objects.filter(period=period).delete()
            rosters = {}
            for (team_name, organization, name), positions in grouped.items():
                department, _ = StaffingDepartment.objects.get_or_create(
                    team=teams.get(team_name), name=name, defaults={'group': organization})
                rosters[(team_name, organization, name)] = StaffingRoster.objects.create(department=department, period=period, as_of=as_of,
                                             source=Path(options['file']).name, first_organization=organization,
                                             people_initialized=options['people'], positions=dict(positions))
            for values in members:
                key = values.pop('key')
                StaffingMember.objects.create(roster=rosters[key], **values)
            for member in StaffingMember.objects.filter(roster__period=period).select_related('roster'):
                member.employee, _ = match_employee(member)
                if member.employee_id:
                    member.save(update_fields=['employee'])
            for team_name, name in retired:
                StaffingDepartment.objects.filter(team=teams.get(team_name), name=name).update(is_active=False)
            from workforce.staffing_history import save_day
            for roster in rosters.values():
                save_day(roster, as_of)
        self.stdout.write(self.style.SUCCESS('岗位人数与人员明细已保存。' if options['people'] else '岗位人数快照已保存，未保存姓名、证件号或联系方式。'))
