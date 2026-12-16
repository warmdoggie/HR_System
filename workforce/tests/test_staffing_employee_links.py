from datetime import date
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase

from workforce.models import Audit, Employee, Period, StaffingApproval, StaffingDepartment, StaffingMember, StaffingRoster


class StaffingIdentityWorkflowTests(TestCase):
    def test_identity_from_employee_admin_links_a_person_without_employee_number(self):
        user = get_user_model().objects.create_superuser('identity-workflow-owner', password=None)
        self.client.force_login(user)
        period = Period.objects.create(month=date(2026, 11, 1))
        department = StaffingDepartment.objects.get(name='美洲业务组')
        response = self.client.post('/admin/workforce/employee/add/', dict(number='',
            name='身份证流程测试员', identity_number='11010519491231002X', _save='保存'))
        self.assertEqual(response.status_code, 302)
        employee = Employee.objects.get(name='身份证流程测试员')
        response = self.client.post('/headcount/people/', dict(action='register', period=period.pk,
            department=department.pk, name=employee.name, employee_number='',
            identity_number='11010519491231002X', effective_on='2026-11-12'))
        self.assertEqual(response.status_code, 201)
        member = StaffingMember.objects.get(pk=response.json()['id'])
        self.assertEqual(member.employee_id, employee.pk)
        response = self.client.post('/admin/workforce/employee/add/', dict(number='',
            name='另一位无工号员工', identity_number='440524188001010014', _save='保存'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Employee.objects.count(), 2)


class StaffingEmployeeLinkTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('employee-link-owner', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.department = StaffingDepartment.objects.get(name='美洲业务组')
        self.target = StaffingDepartment.objects.get(name='欧洲业务组')
        self.employee = Employee.objects.create(number='LINK001', name='关联测试员')
        self.employee.set_identity_number('11010519491231002X')
        self.employee.save()

    def register(self, **overrides):
        payload = dict(action='register', period=self.period.pk, department=self.department.pk,
                       name=self.employee.name, employee_number='', identity_number='11010519491231002X',
                       position='业务员', business_level='L2', effective_on='2026-11-12')
        return self.client.post('/headcount/people/', dict(payload, **overrides))

    def roster(self, period=None, department=None):
        return StaffingRoster.objects.get_or_create(department=department or self.department,
            period=period or self.period, defaults=dict(as_of=date(2026, 11, 1), source='测试',
            positions={'业务员': 1}, people_initialized=True))[0]

    def test_registration_links_existing_employee_and_move_keeps_identity(self):
        response = self.register(effective_on='2026-11-10')
        self.assertEqual(response.status_code, 201)
        member = StaffingMember.objects.get(pk=response.json()['id'])
        self.assertEqual(getattr(member, 'employee_id', None), self.employee.pk)
        StaffingApproval.objects.create(department=self.target, period=self.period, headcount=1, basis='调入名额')
        StaffingRoster.objects.create(department=self.target, period=self.period, as_of=self.period.month,
            source='花名册', people_initialized=True)
        response = self.client.post('/headcount/people/', dict(action='update', period=self.period.pk,
            change_kind='transfer', reason='支援新部门',
            department=self.target.pk, member=member.pk, version=0, name=member.name,
            employee_number=member.employee_number, position='销售支持', business_level='L3',
            effective_on='2026-11-12'))
        self.assertEqual(response.status_code, 200)
        member.refresh_from_db()
        self.assertEqual(member.employee_id, self.employee.pk)
        self.assertEqual(member.roster.department_id, self.target.pk)
        audit = Audit.objects.get(action='调整编制人员')
        self.assertEqual(audit.detail['before']['employee_id'], self.employee.pk)
        self.assertEqual(audit.detail['after']['employee_id'], self.employee.pk)
        self.assertEqual(Employee.objects.filter(number='LINK001').count(), 1)
        response = self.client.get('/headcount/planning/', dict(date='2026-11-11',
            division='业务客户事业部', department=self.department.pk))
        row = next(row for row in response.context['staffing_dashboard']['departments']
                   if row['id'] == self.department.pk)
        self.assertEqual(row['people'][0]['employee_id'], self.employee.pk)

    def test_uncertain_identity_stays_unlinked_without_creating_employee(self):
        before = Employee.objects.count()
        for overrides in [dict(identity_number='', employee_number='LINK001', name='工号姓名不一致'),
                          dict(identity_number='440524188001010014'), dict(name='证件姓名不一致')]:
            with self.subTest(overrides=overrides):
                response = self.register(**overrides)
                self.assertEqual(response.status_code, 201)
                member = StaffingMember.objects.get(pk=response.json()['id'])
                self.assertIsNone(getattr(member, 'employee_id', None))
                member.delete()
        self.assertEqual(Employee.objects.count(), before)

    def test_linked_identity_cannot_be_reassigned_by_editing_identity_number(self):
        response = self.register()
        member = StaffingMember.objects.get(pk=response.json()['id'])
        other = Employee.objects.create(number='LINK002', name='另一位员工')
        other.set_identity_number('440524188001010014')
        other.save()
        response = self.client.post('/headcount/people/', dict(action='update', period=self.period.pk,
            change_kind='correction', reason='核对人员身份',
            department=self.department.pk, member=member.pk, version=0, name=other.name,
            employee_number=other.number, identity_number='440524188001010014',
            position='业务员', business_level='L2', effective_on='2026-11-12'))
        self.assertEqual(response.status_code, 400)
        member.refresh_from_db()
        self.assertEqual(member.employee_id, self.employee.pk)
        self.assertEqual(member.version, 0)

    def test_same_employee_links_across_months_and_is_visible_in_dashboard(self):
        previous = Period.objects.create(month=date(2026, 10, 1))
        response = self.register(period=previous.pk, effective_on='2026-10-31')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.register().status_code, 201)
        self.assertEqual(list(StaffingMember.objects.order_by('roster__period__month').values_list(
            'employee_id', flat=True)), [self.employee.pk, self.employee.pk])
        response = self.client.get('/headcount/planning/', dict(month='2026-11',
            team=self.department.team_id, department=self.department.pk))
        row = next(row for row in response.context['staffing_dashboard']['departments']
                   if row['id'] == self.department.pk)
        self.assertEqual(row['people'][0]['employee_id'], self.employee.pk)

    def test_backfill_previews_then_links_without_rewriting_history_or_headcount(self):
        roster = self.roster()
        member = StaffingMember.objects.create(roster=roster, name=self.employee.name,
            employee_number=self.employee.number, position='业务员')
        member.set_identity_number('11010519491231002X')
        member.save()
        from workforce.staffing_history import save_day
        save_day(roster, date(2026, 11, 1))
        before = list(roster.days.values())
        self.period.closed = True
        self.period.save()
        call_command('link_staffing_employees', stdout=StringIO())
        member.refresh_from_db()
        self.assertIsNone(member.employee_id)
        call_command('link_staffing_employees', commit=True, stdout=StringIO())
        member.refresh_from_db()
        self.assertEqual(member.employee_id, self.employee.pk)
        self.assertEqual(list(roster.days.values()), before)
        roster.refresh_from_db()
        self.assertEqual(roster.positions, {'业务员': 1})
        self.assertEqual(StaffingMember.objects.count(), 1)
        call_command('link_staffing_employees', commit=True, stdout=StringIO())
        self.assertEqual(Audit.objects.filter(action='关联编制员工档案').count(), 1)
        response = self.client.get('/headcount/planning/', dict(date='2026-11-01',
            division='业务客户事业部', department=self.department.pk))
        row = next(row for row in response.context['staffing_dashboard']['departments']
                   if row['id'] == self.department.pk)
        self.assertEqual(row['people'][0]['employee_id'], self.employee.pk)

    def test_backfill_does_not_guess_names_or_link_duplicate_monthly_identities(self):
        roster = self.roster()
        for number, name in [('', self.employee.name), ('440524188001010014', self.employee.name),
                             ('11010519491231002X', '姓名冲突'), ('11010519491231002X', self.employee.name)]:
            member = StaffingMember(roster=roster, name=name, employee_number='LINK001')
            member.set_identity_number(number)
            member.save()
        member = StaffingMember(roster=self.roster(department=self.target), name=self.employee.name)
        member.set_identity_number('11010519491231002X')
        member.save()
        call_command('link_staffing_employees', commit=True, stdout=StringIO())
        self.assertEqual(StaffingMember.objects.filter(employee__isnull=False).count(), 0)
        self.assertFalse(Audit.objects.filter(action='关联编制员工档案').exists())

    def test_import_links_existing_employee(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from openpyxl import Workbook
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'people.xlsx'
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(['姓名', '身份证号', '一级组织', '部门', '岗位', '员工状态'])
            sheet.append([self.employee.name, '11010519491231002x', '业务客户事业部', '美洲业务组', '业务员', '在职'])
            workbook.save(path)
            call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-12',
                         people=True, commit=True, stdout=StringIO())
        member = StaffingMember.objects.get(name=self.employee.name)
        self.assertEqual(getattr(member, 'employee_id', None), self.employee.pk)

    def test_import_rejects_numeric_or_duplicate_identities_without_echoing_numbers(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from openpyxl import Workbook
        cases = [
            [(self.employee.name, 440524188001010014)],
            [(self.employee.name, '11010519491231002X'), ('另一姓名', '11010519491231002X')],
        ]
        for people in cases:
            with self.subTest(people=people), TemporaryDirectory() as directory:
                path = Path(directory) / 'people.xlsx'
                workbook = Workbook()
                sheet = workbook.active
                sheet.append(['姓名', '身份证号', '一级组织', '部门', '岗位', '员工状态'])
                for name, number in people:
                    sheet.append([name, number, '业务客户事业部', '美洲业务组', '业务员', '在职'])
                workbook.save(path)
                with self.assertRaises(CommandError) as caught:
                    call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-12',
                                 people=True, commit=True, stdout=StringIO())
                self.assertNotIn('11010519491231002X', str(caught.exception))
                self.assertNotIn('440524188001010014', str(caught.exception))
                self.assertEqual(StaffingMember.objects.count(), 0)

    def test_import_accepts_same_names_with_distinct_identities(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from openpyxl import Workbook
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'people.xlsx'
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(['姓名', '身份证号码', '一级组织', '部门', '岗位', '员工状态'])
            for number in ['11010519491231002X', '440524188001010014']:
                sheet.append([self.employee.name, number, '业务客户事业部', '美洲业务组', '业务员', '在职'])
            workbook.save(path)
            call_command('import_staffing_roster', str(path), month='2026-11', as_of='2026-11-12',
                         people=True, commit=True, stdout=StringIO())
        self.assertEqual(StaffingMember.objects.count(), 2)
        self.assertEqual(StaffingMember.objects.filter(employee=self.employee).count(), 1)

    def test_identity_is_masked_in_dashboard_history_and_admin(self):
        response = self.register(identity_number=' 11010519491231002x ')
        self.assertEqual(response.status_code, 201)
        member = StaffingMember.objects.get(pk=response.json()['id'])
        response = self.client.get('/headcount/planning/', dict(date='2026-11-12',
            division='业务客户事业部', department=self.department.pk))
        self.assertNotIn('11010519491231002', response.content.decode())
        self.assertNotIn(member.identity_hash, response.content.decode())
        row = next(row for row in response.context['staffing_dashboard']['departments']
                   if row['id'] == self.department.pk)
        self.assertEqual(row['people'][0]['identity_masked'], '**************002X')
        self.assertNotIn('11010519491231002', str(list(Audit.objects.values())))
        self.assertNotIn('11010519491231002', str(list(member.roster.days.values())))
        self.assertNotIn('11010519491231002', str(list(StaffingMember.objects.values())))
        self.assertNotIn('11010519491231002', str(list(Employee.objects.values())))
        response = self.client.get(f'/admin/workforce/employee/{self.employee.pk}/change/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('11010519491231002', response.content.decode())

    def test_duplicate_identity_is_rejected_but_same_names_with_different_identities_are_allowed(self):
        self.assertEqual(self.register().status_code, 201)
        self.assertEqual(self.register(name='不同姓名', employee_number='ANOTHER').status_code, 400)
        response = self.register(identity_number='440524188001010014')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(StaffingMember.objects.count(), 2)

    def test_invalid_identity_does_not_write_or_echo_full_number(self):
        for number in ['110105194912310021', '11010519491331002X', '1234', '11010519491231002*']:
            with self.subTest(number=number):
                response = self.register(identity_number=number)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(number, response.content.decode())
        self.assertEqual(StaffingMember.objects.count(), 0)

    def test_employee_admin_registers_identity_without_showing_full_number(self):
        response = self.client.post('/admin/workforce/employee/add/', dict(
            number='ADMIN-ID', name='档案测试员', identity_number='440524188001010014', _save='保存'))
        self.assertEqual(response.status_code, 302)
        employee = Employee.objects.get(number='ADMIN-ID')
        response = self.register(name='档案测试员', identity_number='440524188001010014')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(StaffingMember.objects.get(pk=response.json()['id']).employee_id, employee.pk)
        response = self.client.post('/admin/workforce/employee/add/', dict(
            number='DUPLICATE-ID', name='重复证件', identity_number='440524188001010014', _save='保存'))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Employee.objects.filter(number='DUPLICATE-ID').exists())
        self.assertNotIn('440524188001010014', response.content.decode())
