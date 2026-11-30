from django.db import migrations


def remove_legacy_approvals(apps, schema_editor):
    Worksheet = apps.get_model('workforce', 'StaffingWorksheet')
    Approval = apps.get_model('workforce', 'StaffingApproval')
    for worksheet in Worksheet.objects.exclude(department=None):
        inputs = worksheet.inputs
        if inputs.get('planning_period') or inputs.get('headcount_source') == 'calculated' or inputs.get('approved') is None:
            continue
        recorded_months = {
            revision.after['approval']['period'] for revision in worksheet.revisions.all()
            if revision.after.get('approval', {}).get('headcount') is not None
        }
        copied = Approval.objects.filter(department_id=worksheet.department_id,
            period__month__gte=worksheet.start_date.replace(day=1), period__month__lte=worksheet.end_date,
            headcount=inputs['approved'], basis=worksheet.basis, is_demo=worksheet.is_demo)
        for approval in copied.select_related('period'):
            if approval.period.month.strftime('%Y-%m') not in recorded_months:
                approval.delete()


class Migration(migrations.Migration):
    dependencies = [('workforce', '0025_staffing_approval')]
    operations = [migrations.RunPython(remove_legacy_approvals, migrations.RunPython.noop)]
