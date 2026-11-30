from datetime import date
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from workforce.models import Audit, Employee, Period, StaffingMember, StaffingRoster
from . import test_personnel_ledger


class EmployeeProfileTests(TestCase):
    setUp = test_personnel_ledger.PersonnelLedgerTests.setUp
    hr = test_personnel_ledger.PersonnelLedgerTests.hr

    def payload(self, **changes):
        return dict(name=self.member.name, number='HR001', identity_number='', version=0,
            member_version=self.member.version, phone='13800138000', email='staff@example.com',
            work_email='staff@company.example', address='测试地址', birth_date='1949-12-31',
            employment_type='full_time', hire_date='2026-11-10', employer='测试公司',
            contract_type='fixed', contract_start='2026-11-10', contract_end='2027-11-09',
            probation_end='2027-02-09', education='bachelor', school='测试大学', major='管理',
            graduation_date='2020-06-30', emergency_name='联系人', emergency_relationship='家人',
            emergency_phone='13900139000', notes='') | changes

    def test_existing_profile_saved_once_and_reused_without_sensitive_audit_values(self):
        response = self.client.post(f'/employees/{self.employee.pk}/', self.payload())
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '13800138000')
        self.assertEqual(self.employee.school, '测试大学')
        self.assertEqual(self.employee.contract_end, date(2027, 11, 9))
        page = self.client.get(f'/employees/member/{self.member.pk}/', follow=True)
        self.assertContains(page, 'staff@example.com')
        self.assertContains(page, '测试大学')
        self.assertNotContains(page, '11010519491231002X')
        audit = str(list(Audit.objects.values_list('detail', flat=True)))
        self.assertNotIn('13800138000', audit)
        self.assertNotIn('测试地址', audit)
        self.assertNotIn(self.employee.identity_hash, audit)
        self.assertEqual(Employee.objects.count(), 1)

    def test_one_save_creates_and_links_profile_from_roster(self):
        self.member.employee = None
        self.member.identity_hash = self.member.identity_tail = ''
        self.member.save()
        self.employee.delete()
        values = self.payload()
        values['identity_number'] = '11010519491231002X'
        response = self.client.post(f'/employees/member/{self.member.pk}/', values)
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertIsNotNone(self.member.employee_id)
        self.assertEqual(self.member.employee.phone, values['phone'])
        self.assertEqual(self.member.identity_hash, self.member.employee.identity_hash)
        self.assertEqual(self.member.employee_number, 'HR001')
        self.assertEqual(Employee.objects.count(), 1)
        self.assertEqual(self.client.post(f'/employees/member/{self.member.pk}/', values).status_code, 409)

    def test_existing_identity_reuses_profile_and_links_authorized_history(self):
        self.member.employee = None
        self.member.save()
        october = Period.objects.create(month=date(2026, 10, 1), closed=True)
        roster = StaffingRoster.objects.create(period=october, department=self.source,
            as_of=october.month, source='历史', people_initialized=True)
        prior = StaffingMember.objects.create(roster=roster, name=self.member.name,
            identity_hash=self.member.identity_hash, identity_tail=self.member.identity_tail)
        self.assertEqual(self.client.post(f'/employees/member/{self.member.pk}/', self.payload()).status_code, 302)
        prior.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual(prior.employee_id, self.employee.pk)
        self.assertEqual(self.member.employee_id, self.employee.pk)
        self.assertEqual(prior.employee_number, '')
        self.assertEqual(Employee.objects.count(), 1)

    def test_same_name_alone_cannot_link_and_failed_save_does_not_echo_identity(self):
        self.member.employee = None
        self.member.identity_hash = self.member.identity_tail = ''
        self.member.save()
        response = self.client.post(f'/employees/member/{self.member.pk}/', self.payload())
        self.assertEqual(response.status_code, 400)
        self.member.refresh_from_db()
        self.assertIsNone(self.member.employee_id)
        values = self.payload()
        values['identity_number'] = '110105194912310021'
        response = self.client.post(f'/employees/member/{self.member.pk}/', values)
        self.assertEqual(response.status_code, 400)
        self.assertNotContains(response, values['identity_number'], status_code=400)

    @override_settings(SHARED_TEST_DATA=True)
    def test_profile_requires_hr_and_current_team_scope(self):
        user = get_user_model().objects.create_user('profile-outsider')
        self.client.force_login(user)
        self.assertEqual(self.client.get('/employees/').status_code, 403)
        self.hr()
        self.assertEqual(self.client.get(f'/employees/{self.employee.pk}/').status_code, 200)
        from workforce.models import StaffingDepartment
        outside = StaffingDepartment.objects.create(name='未授权业务组')
        december = Period.objects.create(month=date(2026, 12, 1))
        roster = StaffingRoster.objects.create(period=december, department=outside, as_of=december.month,
            source='转入', people_initialized=True)
        StaffingMember.objects.create(roster=roster, employee=self.employee, name=self.employee.name)
        self.assertEqual(self.client.get(f'/employees/{self.employee.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload()).status_code, 404)

    def test_stale_version_and_invalid_contract_dates_do_not_overwrite(self):
        values = self.payload()
        values['contract_end'] = '2026-10-01'
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', values).status_code, 400)
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload()).status_code, 302)
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload()).status_code, 409)

    def test_unknown_identity_never_overwrites_an_existing_employee_number(self):
        self.employee.number = 'HR001'
        self.employee.save()
        self.member.employee = None
        self.member.identity_hash = self.member.identity_tail = ''
        self.member.save()
        values = self.payload()
        values['identity_number'] = '440524188001010014'
        self.assertEqual(self.client.post(f'/employees/member/{self.member.pk}/', values).status_code, 400)
        self.assertEqual(Employee.objects.count(), 1)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.identity_tail, '002X')

    def test_profile_updates_current_roster_but_keeps_earlier_day_snapshot(self):
        from workforce.staffing_history import save_day, dated_states
        save_day(self.roster, date(2026, 11, 10))
        old_snapshot = list(self.roster.days.values())
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload(name='更正后的姓名')).status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual((self.member.name, self.member.employee_number), ('更正后的姓名', 'HR001'))
        self.assertEqual(list(self.roster.days.filter(day=date(2026, 11, 10)).values()), old_snapshot)
        current = dated_states([self.roster], date(2026, 11, 20))[self.roster.pk]['people'][0]
        self.assertEqual((current['name'], current['employee_number']), ('更正后的姓名', 'HR001'))
        version = self.member.version
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload(name='更正后的姓名', version=1, phone='13800138001')).status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.version, version)

    def test_hr_can_link_orphan_profile_using_verified_identity_in_one_save(self):
        self.member.employee = None
        self.member.identity_hash = self.member.identity_tail = ''
        self.member.save()
        self.hr()
        response = self.client.post(f'/employees/member/{self.member.pk}/', self.payload(identity_number='11010519491231002X'))
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual(self.member.employee_id, self.employee.pk)

    def test_new_identity_match_preserves_existing_profile_fields_not_entered_again(self):
        self.employee.version = 3
        self.employee.phone = '13800138001'
        self.employee.school = '已有院校'
        self.employee.save()
        self.member.employee = None
        self.member.identity_hash = self.member.identity_tail = ''
        self.member.save()
        self.hr()
        response = self.client.post(f'/employees/member/{self.member.pk}/',
            self.payload(identity_number='11010519491231002X', phone='13800138002', school=''))
        self.assertEqual(response.status_code, 302)
        self.member.refresh_from_db()
        self.employee.refresh_from_db()
        self.assertEqual(self.member.employee_id, self.employee.pk)
        self.assertEqual((self.employee.phone, self.employee.school), ('13800138001', '已有院校'))
        self.assertEqual(self.employee.version, 4)

    def test_new_match_validates_dates_against_preserved_profile_values(self):
        self.employee.contract_start = date(2027, 1, 1)
        self.employee.save()
        self.member.employee = None
        self.member.identity_hash = self.member.identity_tail = ''
        self.member.save()
        response = self.client.post(f'/employees/member/{self.member.pk}/', self.payload(
            identity_number='11010519491231002X', contract_start='', contract_end='2026-12-31'))
        self.assertEqual(response.status_code, 400)
        self.member.refresh_from_db()
        self.assertIsNone(self.member.employee_id)

    def test_directory_filters_pending_and_linked_people_without_contact_details(self):
        page = self.client.get('/employees/', {'department': self.source.pk, 'q': self.employee.name})
        self.assertContains(page, self.employee.name)
        self.assertEqual(page.context['pagination'].paginator.count, 1)
        self.assertEqual(self.client.get('/employees/', {'department': self.target.pk}).context['pagination'].paginator.count, 0)
        self.member.employee = None
        self.member.save()
        page = self.client.get('/employees/', {'view': 'pending', 'department': self.source.pk})
        self.assertContains(page, f'/employees/member/{self.member.pk}/')
        self.assertEqual(page.context['pagination'].paginator.count, 1)

    def test_conflicting_name_is_shown_safely_and_cannot_claim_existing_profile(self):
        self.member.employee = None
        self.member.name = '另一个姓名'
        self.member.save()
        page = self.client.get(f'/employees/member/{self.member.pk}/')
        self.assertContains(page, '身份资料与已有档案不一致')
        self.assertEqual(self.client.post(f'/employees/member/{self.member.pk}/', self.payload()).status_code, 400)
        self.member.refresh_from_db()
        self.assertIsNone(self.member.employee_id)

    def test_identity_cannot_be_edited_from_roster_or_legacy_admin(self):
        response = test_personnel_ledger.PersonnelLedgerTests.adjust(self,
            change_kind='correction', employee_number='ANOTHER')
        self.assertEqual(response.status_code, 400)
        page = self.client.get(f'/admin/workforce/employee/{self.employee.pk}/change/')
        self.assertContains(page, '打开员工档案')
        self.assertNotContains(page, 'name="phone"')
        self.assertEqual(self.client.post(f'/admin/workforce/employee/{self.employee.pk}/change/',
            dict(name='不可覆盖', number='ANOTHER', _save='保存')).status_code, 403)

    def test_legacy_admin_creation_does_not_copy_identity_hash_into_audit(self):
        self.assertEqual(self.client.post('/admin/workforce/employee/add/', dict(
            name='新档案', number='NEW', identity_number='440524188001010014', _save='保存')).status_code, 302)
        created = Employee.objects.get(number='NEW')
        self.assertNotIn(created.identity_hash, str(list(Audit.objects.values_list('detail', flat=True))))

    def test_newer_monthly_assignment_revokes_former_team_profile_access(self):
        from workforce.models import Assignment, Organization
        self.hr()
        outside = Organization.objects.create(name='未授权核算组织', code='PROFILE-OUTSIDE')
        december = Period.objects.create(month=date(2026, 12, 1))
        Assignment.objects.create(employee=self.employee, period=december, organization=outside,
            position='业务员', grade='L2')
        self.assertEqual(self.client.get(f'/employees/{self.employee.pk}/').status_code, 404)
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload()).status_code, 404)
        page = self.client.get('/employees/', {'month': '2026-11'})
        self.assertNotContains(page, self.employee.name)

    def test_future_open_roster_keeps_using_master_identity(self):
        from workforce.staffing_history import save_day
        december = Period.objects.create(month=date(2026, 12, 1))
        roster = StaffingRoster.objects.create(period=december, department=self.source,
            as_of=december.month, source='预建名单', people_initialized=True)
        future = StaffingMember.objects.create(roster=roster, employee=self.employee, name=self.employee.name,
            employee_number='OLD', position='业务员')
        save_day(roster, december.month)
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', self.payload(name='更正后的姓名')).status_code, 302)
        future.refresh_from_db()
        self.assertEqual((future.name, future.employee_number), ('更正后的姓名', 'HR001'))
        self.assertEqual(roster.days.get().people[0]['employee_number'], 'HR001')
