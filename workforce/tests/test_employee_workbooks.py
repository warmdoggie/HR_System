from io import BytesIO
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from openpyxl import load_workbook

from workforce.models import Audit, Employee, StaffingMember
from . import test_employee_profiles


class EmployeeWorkbookTests(TestCase):
    setUp = test_employee_profiles.EmployeeProfileTests.setUp
    hr = test_employee_profiles.EmployeeProfileTests.hr

    def download(self, **filters):
        response = self.client.get('/employees/export/', {'month': '2026-11', **filters})
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response['Content-Type'])
        return load_workbook(BytesIO(response.content))

    def edit(self, book, **fields):
        sheet = book['人员信息']
        headers = [cell.value for cell in sheet[1]]
        for field, value in fields.items():
            label = Employee._meta.get_field(field).verbose_name
            sheet.cell(2, headers.index(label) + 1, value)
        return book

    def upload(self, book):
        output = BytesIO()
        book.save(output)
        return self.client.post('/employees/upload/', {'file': SimpleUploadedFile('人员.xlsx', output.getvalue())})

    def confirm(self, response, **extra):
        self.assertEqual(response.status_code, 200)
        batch = response.context['batch']
        return self.client.post(f'/employees/upload/{batch.pk}/', {
            'review': response.context['review_token'], **extra})

    def test_export_contains_current_filtered_data_and_stable_reference(self):
        self.employee.phone = '13800138000'
        self.employee.save()
        other = Employee.objects.create(name='另一人', phone='13900139000')
        StaffingMember.objects.create(roster=self.roster, employee=other, name=other.name)
        book = self.download(q=self.employee.name)
        self.assertEqual(book['人员信息'].max_row, 2)
        values = [cell.value for cell in book['人员信息'][2]]
        self.assertEqual(values[0], str(self.employee.pk))
        self.assertIn('13800138000', values)
        self.assertNotIn('11010519491231002X', str(values))
        selected = self.download(selected=[str(other.pk)])
        self.assertEqual(selected['人员信息'].cell(2, 1).value, str(other.pk))

    def test_preview_does_not_write_and_confirmation_updates_roster_and_export(self):
        preview = self.upload(self.edit(self.download(), name='更正姓名', phone='13800138001', number='001'))
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, '更正姓名')
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '')
        self.assertEqual(self.confirm(preview).status_code, 302)
        self.member.refresh_from_db()
        self.assertEqual((self.member.name, self.member.employee_number), ('更正姓名', '001'))
        self.assertIn('13800138001', [cell.value for cell in self.download()['人员信息'][2]])
        self.assertNotIn('13800138001', str(list(Audit.objects.values_list('detail', flat=True))))

    def test_repeat_file_and_confirmation_are_noops(self):
        book = self.edit(self.download(), phone='13800138001')
        first = self.upload(book)
        self.assertEqual(self.confirm(first).status_code, 302)
        self.employee.refresh_from_db()
        version = self.employee.version
        self.assertEqual(self.confirm(first).status_code, 302)
        second = self.upload(book)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.context['changed_count'], 0)
        self.assertEqual(self.confirm(second).status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.version, version)

    def test_old_sheet_merges_different_fields_without_reverting_new_data(self):
        book = self.edit(self.download(), phone='13800138001')
        Employee.objects.filter(pk=self.employee.pk).update(email='new@example.com', version=1)
        self.assertEqual(self.confirm(self.upload(book)).status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.phone, self.employee.email), ('13800138001', 'new@example.com'))

    def test_same_field_conflict_requires_choice_and_rechecks_before_write(self):
        book = self.edit(self.download(), phone='13800138001')
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138002', version=1)
        preview = self.upload(book)
        self.assertContains(preview, '13800138002')
        self.assertEqual(preview.context['conflict_count'], 1)
        self.assertEqual(self.confirm(preview).status_code, 409)
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138003', version=2)
        stale = self.confirm(preview, **{f'choice_{self.employee.pk}_phone': 'incoming'})
        self.assertEqual(stale.status_code, 409)
        self.assertContains(stale, '13800138003', status_code=409)
        response = self.client.post(f'/employees/upload/{preview.context["batch"].pk}/', {
            'review': stale.context['review_token'], f'choice_{self.employee.pk}_phone': 'incoming'})
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '13800138001')

    def test_keep_current_conflict_still_applies_independent_change(self):
        book = self.edit(self.download(), phone='13800138001', email='upload@example.com')
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138002', version=1)
        preview = self.upload(book)
        self.assertEqual(self.confirm(preview, **{f'choice_{self.employee.pk}_phone': 'current'}).status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.phone, self.employee.email), ('13800138002', 'upload@example.com'))

    def test_invalid_row_prevents_any_writes(self):
        preview = self.upload(self.edit(self.download(), email='invalid email', phone='13800138001'))
        self.assertEqual(preview.status_code, 400)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '')

    def test_blank_preserves_and_explicit_clear_removes_value(self):
        self.employee.phone = '13800138000'
        self.employee.save()
        blank = self.upload(self.edit(self.download(), phone=''))
        self.assertEqual(self.confirm(blank).status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '13800138000')
        clear = self.upload(self.edit(self.download(), phone='【清空】'))
        self.assertEqual(self.confirm(clear).status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '')

    def test_rejects_duplicate_reference_and_modified_download_marker(self):
        book = self.download()
        book['人员信息'].append([cell.value for cell in book['人员信息'][2]])
        self.assertEqual(self.upload(book).status_code, 400)
        book = self.download()
        book['_校验'].cell(1, 1).value = 'tampered'
        self.assertEqual(self.upload(book).status_code, 400)

    def test_current_permissions_apply_on_download_upload_and_confirm(self):
        book = self.edit(self.download(), phone='13800138001')
        user = self.hr()
        preview = self.upload(book)
        self.assertEqual(preview.status_code, 200)
        user.revenueteamaccess_set.all().delete()
        self.assertEqual(self.client.get('/employees/export/', {'selected': self.employee.pk}).status_code, 404)
        self.assertEqual(self.upload(book).status_code, 404)
        self.assertEqual(self.confirm(preview).status_code, 404)

    def test_commit_revalidates_combined_dates_atomically(self):
        book = self.edit(self.download(), contract_end='2027-01-01', phone='13800138001')
        preview = self.upload(book)
        Employee.objects.filter(pk=self.employee.pk).update(contract_start='2028-01-01', version=1)
        self.assertEqual(self.confirm(preview).status_code, 400)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '')

    def test_invalid_second_person_rolls_back_first_person(self):
        other = Employee.objects.create(name='尚未核验身份', number='T002')
        StaffingMember.objects.create(roster=self.roster, employee=other, name=other.name)
        book = self.edit(self.download(), phone='13800138001')
        headers = [cell.value for cell in book['人员信息'][1]]
        book['人员信息'].cell(3, headers.index('手机') + 1, '13900139000')
        preview = self.upload(book)
        self.assertEqual(preview.status_code, 400)
        self.assertContains(preview, '身份', status_code=400)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '')

    def test_other_company_cannot_upload_or_confirm_original_company_file(self):
        from workforce.models import Company, CompanyMembership
        book = self.edit(self.download(), phone='13800138001')
        preview = self.upload(book)
        other = Company.objects.create(name='独立公司')
        CompanyMembership.objects.create(company=other, user=self.owner)
        session = self.client.session
        session['company_id'] = other.pk
        session.save()
        output = BytesIO()
        book.save(output)
        response = self.client.post('/employees/upload/', {'_company': other.pk,
            'file': SimpleUploadedFile('人员.xlsx', output.getvalue())})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, '不属于当前公司', status_code=400)
        self.assertEqual(self.client.post(f'/employees/upload/{preview.context["batch"].pk}/', {
            '_company': other.pk, 'review': preview.context['review_token']}).status_code, 404)

    @override_settings(SHARED_TEST_DATA=True)
    def test_another_hr_cannot_read_or_confirm_someone_elses_preview(self):
        preview = self.upload(self.edit(self.download(), phone='13800138001'))
        self.hr()
        url = f'/employees/upload/{preview.context["batch"].pk}/'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {'review': preview.context['review_token']}).status_code, 404)

    def test_ordinary_viewer_cannot_use_personnel_editing_endpoints(self):
        from django.contrib.auth import get_user_model
        viewer = get_user_model().objects.create_user('profile-viewer')
        self.client.force_login(viewer)
        self.assertEqual(self.client.get('/employees/export/').status_code, 403)
        self.assertEqual(self.client.get('/employees/upload/').status_code, 403)

    def test_formulas_and_department_edits_are_not_silently_imported(self):
        book = self.edit(self.download(), phone='=1+1')
        self.assertEqual(self.upload(book).status_code, 400)
        book = self.download()
        book['人员信息'].cell(2, 2, '替换部门')
        response = self.upload(book)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, '办理人事异动', status_code=400)

    def test_download_preserves_leading_zero_and_formula_like_text(self):
        self.employee.number = '00001'
        self.employee.notes = '=not a formula'
        self.employee.save()
        book = self.download()
        cells = {cell.value: cell for cell in book['人员信息'][2]}
        self.assertEqual(cells['00001'].data_type, 's')
        self.assertEqual(cells['=not a formula'].data_type, 's')

    @override_settings(SHARED_TEST_DATA=True)
    def test_profile_snapshots_are_not_exposed_in_generic_import_admin(self):
        from django.contrib.auth import get_user_model
        from django.contrib.auth.models import Permission
        from workforce.models import ImportBatch
        preview = self.upload(self.edit(self.download(), phone='13800138001'))
        export = ImportBatch.objects.get(kind='employee_export')
        viewer = get_user_model().objects.create_user('batch-viewer', is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename='view_importbatch'))
        self.client.force_login(viewer)
        listing = self.client.get('/admin/workforce/importbatch/')
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.context['cl'].result_count, 0)
        for batch in [export, preview.context['batch']]:
            page = self.client.get(f'/admin/workforce/importbatch/{batch.pk}/change/')
            self.assertNotEqual(page.status_code, 200)
            self.assertEqual(self.client.get(f'/imports/?batch={batch.pk}').status_code, 404)

    def test_more_than_one_thousand_conflict_choices_can_be_confirmed(self):
        from workforce.employee_profiles import profile_values
        from workforce.models import ImportBatch
        employees = Employee.objects.bulk_create([Employee(name=f'批量核对{i}', phone='系统值',
            identity_hash=f'fixture-{i}') for i in range(1001)])
        rows = [dict(id=employee.pk, row=index + 2, baseline=profile_values(employee) | {'phone': '下载值'},
            values=profile_values(employee) | {'phone': '填写值'}) for index, employee in enumerate(employees)]
        batch = ImportBatch.objects.create(owner=self.owner, kind='employee_upload', rows=rows)
        preview = self.client.get(f'/employees/upload/{batch.pk}/')
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context['conflict_count'], 1001)
        response = self.confirm(preview, choices=json.dumps({f'choice_{employee.pk}_phone': 'current' for employee in employees}))
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertTrue(batch.committed)
        self.assertEqual(batch.metadata['changed'], 0)

    def test_malformed_conflict_choices_do_not_commit(self):
        preview = self.upload(self.edit(self.download(), phone='13800138001'))
        for choices in ['[]', '{', '{"unexpected": "incoming"}']:
            with self.subTest(choices=choices):
                self.assertEqual(self.confirm(preview, choices=choices).status_code, 400)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '')

    def test_commit_failure_rolls_back_every_person_and_audit(self):
        other = Employee(name='第二名核对人员')
        other.set_identity_number('440524188001010014')
        other.save()
        book = self.edit(self.download(), phone='13800138001')
        headers = [cell.value for cell in book['人员信息'][1]]
        book['人员信息'].cell(3, headers.index('工号') + 1, 'TAKEN-LATER')
        preview = self.upload(book)
        self.assertEqual(preview.status_code, 200)
        Employee.objects.create(name='并发占用工号的员工', number='TAKEN-LATER')
        before = Audit.objects.count()
        self.assertEqual(self.confirm(preview).status_code, 400)
        self.employee.refresh_from_db()
        other.refresh_from_db()
        preview.context['batch'].refresh_from_db()
        self.assertEqual(self.employee.phone, '')
        self.assertIsNone(other.number)
        self.assertEqual(Audit.objects.count(), before)
        self.assertFalse(preview.context['batch'].committed)


class EmployeeOnlineMergeTests(TestCase):
    setUp = test_employee_profiles.EmployeeProfileTests.setUp

    def form_values(self):
        page = self.client.get(f'/employees/{self.employee.pk}/')
        form = page.context['form']
        self.assertIn('baseline', form.fields)
        return {name: form[name].value() if form[name].value() is not None else '' for name in form.fields}

    def test_online_stale_form_merges_only_changed_fields(self):
        values = self.form_values()
        Employee.objects.filter(pk=self.employee.pk).update(email='new@example.com', version=1)
        response = self.client.post(f'/employees/{self.employee.pk}/', values | {'phone': '13800138001'})
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.phone, self.employee.email), ('13800138001', 'new@example.com'))

    def test_online_conflict_displays_three_values_and_explicit_resolution(self):
        values = self.form_values()
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138002', version=1)
        response = self.client.post(f'/employees/{self.employee.pk}/', values | {'phone': '13800138001'})
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, '13800138002', status_code=409)
        self.assertEqual(self.client.post(f'/employees/{self.employee.pk}/', values | {
            'phone': '13800138001', 'review': response.context['review_token'], 'choice_phone': 'current'}).status_code, 302)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '13800138002')

    def test_review_token_cannot_replace_original_form_baseline(self):
        values = self.form_values()
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138002', version=1)
        response = self.client.post(f'/employees/{self.employee.pk}/', values | {'phone': '13800138001'})
        self.assertEqual(response.status_code, 409)
        response = self.client.post(f'/employees/{self.employee.pk}/', values | {
            'phone': '13800138001', 'baseline': response.context['review_token']})
        self.assertEqual(response.status_code, 400)

    def test_online_conflict_choice_does_not_overwrite_a_newer_change(self):
        values = self.form_values()
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138002', version=1)
        response = self.client.post(f'/employees/{self.employee.pk}/', values | {'phone': '13800138001'})
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138003', version=2)
        response = self.client.post(f'/employees/{self.employee.pk}/', values | {
            'phone': '13800138001', 'review': response.context['review_token'], 'choice_phone': 'incoming'})
        self.assertEqual(response.status_code, 409)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.phone, '13800138003')

    def test_linked_roster_opens_canonical_profile_with_merge_protection(self):
        response = self.client.get(f'/employees/member/{self.member.pk}/')
        self.assertRedirects(response, f'/employees/{self.employee.pk}/')

    def test_repeated_review_keeps_all_conflicts_available_for_one_confirmation(self):
        values = self.form_values()
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138002', email='other@example.com', version=1)
        changes = {'phone': '13800138001', 'email': 'mine@example.com'}
        first = self.client.post(f'/employees/{self.employee.pk}/', values | changes)
        Employee.objects.filter(pk=self.employee.pk).update(phone='13800138003', version=2)
        second = self.client.post(f'/employees/{self.employee.pk}/', values | changes | {
            'review': first.context['review_token'], 'choice_phone': 'incoming', 'choice_email': 'incoming'})
        self.assertEqual(second.status_code, 409)
        self.assertEqual({item['field'] for item in second.context['conflicts']}, {'phone', 'email'})
        final = self.client.post(f'/employees/{self.employee.pk}/', values | changes | {
            'review': second.context['review_token'], 'choice_phone': 'incoming', 'choice_email': 'incoming'})
        self.assertEqual(final.status_code, 302)
