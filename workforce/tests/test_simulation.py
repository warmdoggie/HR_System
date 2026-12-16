import json
from datetime import date
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from openpyxl import load_workbook

from django.contrib.auth import get_user_model
from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.db.models import Sum
from django.test import TestCase, override_settings

from workforce import models as m
from workforce.personnel import current_terms
from workforce.revenue import target_groups
from workforce.operating import cost_waterfall
from workforce.simulation_data import complete_simulation_data


@override_settings(DEMO_MODE=True, ALLOW_SAMPLE_SEED=True)
class SimulationTests(TestCase):
    def seed(self, **kwargs):
        self.assertIn('seed_simulation', get_commands(), '缺少独立模拟库初始化命令')
        call_command('seed_simulation', stdout=StringIO(), **kwargs)

    def test_complete_profiles_and_consistent_business_data(self):
        self.seed()
        self.assertEqual(m.Employee.objects.count(), 100)
        self.assertEqual(m.StaffingDepartment.objects.filter(is_active=True).count(), 10)
        self.assertEqual(m.Period.objects.count(), 2)
        current = m.Period.objects.latest('month')
        self.assertEqual(m.StaffingMember.objects.filter(roster__period=current).count(), 100)
        self.assertEqual(m.StaffingMember.objects.filter(roster__period=current, left_on__isnull=True).count(), 98)
        for employee in m.Employee.objects.all():
            for field in ['number', 'identity_hash', 'birth_date', 'gender', 'phone', 'email',
                          'work_email', 'address', 'hire_date', 'employer', 'contract_type',
                          'contract_start', 'contract_end', 'probation_end', 'education',
                          'school', 'major', 'graduation_date', 'emergency_name',
                          'emergency_relationship', 'emergency_phone']:
                self.assertTrue(getattr(employee, field), (employee.number, field))
            employee.full_clean()
        self.assertFalse(m.StaffingMember.objects.filter(employee__isnull=True).exists())
        self.assertEqual(set(m.PersonnelMovement.objects.values_list('kind', flat=True)),
                         {kind for kind, _ in m.PersonnelMovement.KINDS})
        for assignment in m.Assignment.objects.all():
            self.assertEqual(assignment.businessallocation_set.aggregate(total=Sum('ratio'))['total'], 1)
            assignment.full_clean()
        for member in m.StaffingMember.objects.filter(roster__period=current).select_related('employee', 'roster'):
            self.assertEqual(member.identity_hash, member.employee.identity_hash)
            assignment = m.Assignment.objects.get(employee=member.employee, period=current)
            self.assertEqual(assignment.organization_id, member.roster.department.organization_id)
            self.assertEqual(assignment.position, member.position)
            self.assertEqual(assignment.at_end, member.left_on is None)
        self.assertTrue(m.RecruitmentHold.objects.filter(status='waiting').exists())
        self.assertEqual(m.RecruitmentArrival.objects.count(), 4)
        self.assertEqual(m.PersonnelBudgetVersion.objects.count(), 10)
        promotion = m.PersonnelMovement.objects.get(kind='promotion')
        self.assertNotEqual(promotion.before['job_grade'], promotion.after['job_grade'])
        self.assertGreater(promotion.new_salary, promotion.old_salary)

    def test_annual_budget_combines_actual_payroll_and_new_grade_median(self):
        self.seed()
        current = m.Period.objects.latest('month')
        record = m.PersonnelBudgetVersion.objects.filter(department__organization__code='SALES').get()
        for row in record.rows:
            members = m.StaffingMember.objects.filter(roster__period=current,
                roster__department=record.department, position=row['岗位名称'], left_on__isnull=True)
            salaries = [current_terms(member)['old_salary'] for member in members
                if current_terms(member)['previous_grade'] == row['职级']]
            self.assertIn('在编月实际薪酬合计', row)
            self.assertEqual(Decimal(row['在编月实际薪酬合计']), sum(salaries, Decimal(0)))
            self.assertEqual(int(row['新增编制']), int(row['编制数']) - len(salaries))
        self.assertFalse(m.ImportBatch.objects.filter(kind='member_budget').exists())

    def test_annual_goals_match_department_totals_with_varied_monthly_income(self):
        self.seed()
        for name, annual, october, november in [
                ('市场事业部', 4800000, 368000, 416000),
                ('产品研发事业部', 9600000, 744000, 832000),
                ('运营支持中心', 7200000, 552000, 576000)]:
            team = m.RevenueUnit.objects.get(name=name, is_team=True)
            for month, expected in [(10, october), (11, november)]:
                with self.subTest(team=name, month=month):
                    period = m.Period.objects.get(month=date(2026, month, 1))
                    goal = m.RevenueGoal.objects.get(unit=team, period=period)
                    department_total = m.RevenueGoal.objects.filter(unit__parent=team, period=period
                        ).aggregate(total=Sum('value'))['total']
                    income = m.Output.objects.filter(period=period,
                        organization__staffing_department__team=team).aggregate(total=Sum('revenue'))['total']
                    self.assertEqual(goal.effective_dates, (date(2026, 1, 1), date(2026, 12, 31)))
                    self.assertEqual(goal.value, annual)
                    self.assertEqual(department_total, annual)
                    self.assertEqual(income, expected)

    def test_budget_scenarios_use_normal_versions_and_reject_incomplete_inputs(self):
        self.seed()
        self.assertIn('seed_budget_scenarios', get_commands())
        user = get_user_model().objects.create_superuser('scenario-admin', password=None)
        with TemporaryDirectory() as directory:
            call_command('seed_budget_scenarios', company=1, owner=user.username,
                         output=directory, stdout=StringIO())
            report = json.loads((Path(directory) / 'scenarios.json').read_text(encoding='utf-8'))
            self.assertEqual(len(report['invalid']), 4)
            self.assertTrue(all(row['errors'] for row in report['invalid']))
            self.assertEqual(report['versions'], ['模拟统一V1', '模拟统一V2', '模拟统一V2.1'])
            count = m.PersonnelBudgetVersion.objects.count()
            original = load_workbook(Path(directory) / '模拟统一V1.xlsx')
            original_rows = list(original['人员预算'].values)
            original.close()
            movement = m.PersonnelMovement.objects.exclude(new_salary=None).latest('pk')
            m.PersonnelMovement.objects.filter(pk=movement.pk).update(new_salary=movement.new_salary + 1000)
            call_command('seed_budget_scenarios', company=1, owner=user.username,
                         output=directory, stdout=StringIO())
            self.assertEqual(m.PersonnelBudgetVersion.objects.count(), count)
            repeated = load_workbook(Path(directory) / '模拟统一V1.xlsx')
            self.assertEqual(list(repeated['人员预算'].values), original_rows)
            repeated.close()
            self.assertFalse(m.ImportBatch.objects.filter(kind='member_budget').exists())

    def test_all_teams_have_complete_department_goals_and_cost_comparison(self):
        self.seed()
        user = get_user_model().objects.get(username='hrbp')
        orgs = m.Organization.objects.all()
        for period in m.Period.objects.all():
            teams, _ = target_groups(user, orgs, period)
            self.assertEqual([len(team['departments']) for team in teams], [3, 3, 4])
            for team in teams:
                self.assertEqual(team['missing'], 0)
                self.assertTrue(team['has_department_total'])
                self.assertEqual(team['gap'], 0)
                self.assertTrue(all(row['group'] != '未分类部门' for row in team['departments']))
        self.assertTrue(cost_waterfall(orgs, m.Period.objects.latest('month'))['rows'])
        self.assertEqual(m.StaffingDepartment.objects.filter(revenue_unit__isnull=True).count(), 8)
        self.assertEqual(complete_simulation_data(), {'目标部门': 0, '月度目标': 0, '零成本记录': 0})
        future = m.Period.objects.create(month=date(2027, 1, 1))
        extra = m.StaffingDepartment.objects.create(name='后续用户新增部门', team=m.RevenueUnit.objects.filter(is_team=True).first())
        complete_simulation_data()
        self.assertFalse(m.RevenueGoal.objects.filter(period=future).exists())
        self.assertFalse(m.RevenueUnit.objects.filter(organization=extra.organization).exists())

    def test_refuses_nonempty_database_without_changes(self):
        employee = m.Employee.objects.create(name='原有人员', number='KEEP')
        counts = (m.Employee.objects.count(), m.StaffingDepartment.objects.count())
        with self.assertRaises(CommandError):
            self.seed()
        self.assertEqual(counts, (m.Employee.objects.count(), m.StaffingDepartment.objects.count()))
        self.assertTrue(m.Employee.objects.filter(pk=employee.pk, number='KEEP').exists())

    @override_settings(ALLOW_SAMPLE_SEED=False)
    def test_cannot_seed_regular_environment(self):
        with self.assertRaises(CommandError):
            self.seed()
        self.assertFalse(m.Employee.objects.exists())

    def test_configuration_and_export_are_portable(self):
        source = Path(__file__).parents[1] / 'data' / 'simulation.json'
        self.assertTrue(source.exists(), '缺少可迁移的模拟公司配置')
        spec = json.loads(source.read_text(encoding='utf-8'))
        spec['company'] = '另一家模拟公司'
        spec['number_prefix'] = 'OTHER'
        spec['departments'][0]['name'] = '定制销售部'
        with TemporaryDirectory() as directory:
            config = Path(directory) / 'config.json'
            output = Path(directory) / 'profiles.json'
            config.write_text(json.dumps(spec, ensure_ascii=False), encoding='utf-8')
            self.seed(spec=str(config), export=str(output))
            exported = json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(len(exported['employees']), 100)
            self.assertTrue(m.Employee.objects.filter(number='OTHER0001', employer=spec['company']).exists())
            self.assertTrue(m.StaffingDepartment.objects.filter(name='定制销售部').exists())
            self.assertNotIn('identity_hash', output.read_text(encoding='utf-8'))

    def test_pages_render_with_simulated_data(self):
        self.seed()
        user = get_user_model().objects.create_superuser('tester', password='test-only-password')
        self.client.force_login(user)
        for url in ['/', '/employees/', '/movements/', '/headcount/', '/hiring/', '/budgets/',
                    '/budgets/simulation/', '/targets/', '/costs/', '/analysis/']:
            response = self.client.get(url, follow=True)
            self.assertEqual(response.status_code, 200, url)
