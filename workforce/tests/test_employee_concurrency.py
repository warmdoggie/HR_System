from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import TransactionTestCase

from workforce.employee_profiles import ProfileConflict, profile_values
from workforce.employee_workbooks import commit, preview
from workforce.models import Audit, Employee, ImportBatch, Period


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locks')
class EmployeeConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('profile-concurrency', password=None)
        Period.objects.create(month=date(2026, 11, 1))
        self.employee = Employee(name='并发资料测试')
        self.employee.set_identity_number('11010519491231002X')
        self.employee.save()

    def batch(self, changes):
        baseline = profile_values(self.employee)
        batch = ImportBatch.objects.create(owner=self.user, kind='employee_upload', rows=[dict(
            id=self.employee.pk, row=2, baseline=baseline, values=baseline | changes)])
        return batch.pk, preview(self.user, batch)['review_token']

    def concurrent(self, batches):
        barrier = Barrier(2)

        def confirm(item):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                commit(self.user, item[0], item[1], {})
                return 'saved'
            except ProfileConflict:
                return 'conflict'
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            return list(executor.map(confirm, batches))

    def test_same_field_concurrent_commits_detect_conflict(self):
        batches = [self.batch({'phone': value}) for value in ['13800000001', '13800000002']]
        self.assertCountEqual(self.concurrent(batches), ['saved', 'conflict'])
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.version, 1)
        self.assertEqual(ImportBatch.objects.filter(committed=True).count(), 1)

    def test_different_fields_concurrent_commits_both_survive(self):
        batches = [self.batch({'phone': '13800000001'}), self.batch({'email': 'other@example.com'})]
        self.assertEqual(self.concurrent(batches), ['saved', 'saved'])
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.phone, self.employee.email), ('13800000001', 'other@example.com'))
        self.assertEqual(self.employee.version, 2)

    def test_same_batch_concurrent_confirmations_write_once(self):
        batch = self.batch({'phone': '13800000001'})
        self.assertEqual(self.concurrent([batch, batch]), ['saved', 'saved'])
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.version, 1)
        self.assertEqual(Audit.objects.filter(action='维护员工档案').count(), 1)
