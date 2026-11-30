from datetime import date
from concurrent.futures import ThreadPoolExecutor
from threading import Event, local
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.test import TransactionTestCase

from workforce.models import Employee, Period, StaffingApproval, StaffingDepartment, StaffingMember, StaffingRoster
from workforce.staffing_people import save_member
from workforce import hiring, personnel
from . import test_concurrency


@skipUnless(connection.vendor == 'postgresql', '人员调动并发锁校验需使用PostgreSQL')
class StaffingMovementConcurrencyTests(TransactionTestCase):
    parallel = test_concurrency.ConcurrencyTests.parallel

    def test_two_transfers_cannot_take_the_same_last_seat(self):
        owner = get_user_model().objects.create_superuser('调动并发管理员', password=None)
        period = Period.objects.create(month=date(2026, 11, 1))
        source = StaffingDepartment.objects.create(name='调出组')
        target = StaffingDepartment.objects.create(name='调入组')
        StaffingApproval.objects.create(department=target, period=period, headcount=1,
            position_headcounts={'业务员': 1}, basis='最后一个名额')
        source_roster = StaffingRoster.objects.create(department=source, period=period,
            as_of=period.month, source='已核对', people_initialized=True, positions={'业务员': 2})
        target_roster = StaffingRoster.objects.create(department=target, period=period,
            as_of=period.month, source='已核对', people_initialized=True)
        members = []
        for index in range(2):
            employee = Employee.objects.create(number=f'TRANSFER-{index}', name=f'调动人员{index}')
            members.append(StaffingMember.objects.create(roster=source_roster, employee=employee,
                name=employee.name, position='业务员'))

        def transfer(index):
            member = members[index]
            try:
                save_member(owner, dict(period=period, department=target, member=member.pk,
                    version=0, name=member.name, employee_number='', position='业务员', business_level='',
                    change_kind='transfer', reason='调动确认', effective_on=date(2026, 11, 12)), update=True)
                return 'accepted'
            except ValidationError:
                return 'blocked'

        self.assertCountEqual(self.parallel(transfer), ['accepted', 'blocked'])
        self.assertEqual(target_roster.members.count(), 1)
        self.assertEqual(source_roster.members.count(), 1)

    def test_current_transfer_and_historical_edit_do_not_deadlock_across_entries(self):
        owner = get_user_model().objects.create_superuser('跨月调动管理员', password=None)
        source = StaffingDepartment.objects.create(name='跨月调出组')
        target = StaffingDepartment.objects.create(name='跨月调入组')
        employee = Employee.objects.create(number='CROSS-MONTH', name='跨月员工')
        members = {}
        for month in [10, 11]:
            period = Period.objects.create(month=date(2026, month, 1))
            StaffingApproval.objects.create(department=target, period=period, headcount=1, basis='调入名额')
            for department in [source, target]:
                roster = StaffingRoster.objects.create(department=department, period=period,
                    as_of=period.month, source='花名册', people_initialized=True)
                if department == source:
                    members[month] = StaffingMember.objects.create(roster=roster, employee=employee,
                        name=employee.name, position='业务员')
        current_lock_reached, departments_locked = Event(), Event()
        thread_state = local()
        original_capacity_rows = hiring.capacity_rows

        def coordinate_capacity(*args, **kwargs):
            result = original_capacity_rows(*args, **kwargs)
            if thread_state.month == 10:
                departments_locked.set()
                self.assertTrue(current_lock_reached.wait(10))
            return result

        def observe_current_locks(execute, sql, params, many, context):
            if 'FOR UPDATE' in sql and 'FROM "workforce_staffingdepartment"' in sql:
                current_lock_reached.set()
            result = execute(sql, params, many, context)
            if 'FOR UPDATE' in sql and 'FROM "workforce_employee"' in sql:
                current_lock_reached.set()
            return result

        def transfer(month):
            close_old_connections()
            thread_state.month = month
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '15s'")
                member = members[month]
                values = dict(department=target, position='销售支持', effective_on=date(2026, month, 12),
                    reason='调动', version=0)
                if month == 11:
                    self.assertTrue(departments_locked.wait(10))
                    with connection.execute_wrapper(observe_current_locks):
                        personnel.register_movement(owner, member, values | dict(last_event=0, kind='transfer',
                            previous_status='', previous_grade='', job_grade='', old_salary=None, new_salary=None))
                else:
                    save_member(owner, values | dict(period=member.roster.period, member=member.pk,
                        name=member.name, employee_number='', business_level='', change_kind='transfer'), update=True)
                return 'accepted'
            except ValidationError as error:
                self.assertIn('后续月份花名册', str(error))
                return 'historical edit blocked'
            finally:
                close_old_connections()

        with patch('django.utils.timezone.localdate', return_value=date(2026, 11, 25)), \
                patch.object(hiring, 'capacity_rows', coordinate_capacity):
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(transfer, [11, 10])), ['accepted', 'historical edit blocked'])
        members[11].refresh_from_db()
        members[10].refresh_from_db()
        self.assertEqual(members[11].roster.department_id, target.pk)
        self.assertEqual(members[10].roster.department_id, source.pk)
