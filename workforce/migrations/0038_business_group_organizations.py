from django.db import migrations, models
import django.db.models.deletion


def link_organizations(apps, schema_editor):
    Department = apps.get_model('workforce', 'StaffingDepartment')
    Organization = apps.get_model('workforce', 'Organization')
    Unit = apps.get_model('workforce', 'RevenueUnit')
    for department in Department.objects.select_related('revenue_unit').order_by('pk'):
        linked = department.revenue_unit.organization_id if department.revenue_unit_id else None
        organization = (Organization.objects.get(pk=linked) if linked else
                        Organization.objects.create(code=f'BG-{department.pk}', name=department.name))
        Department.objects.filter(pk=department.pk).update(organization=organization)
        if department.revenue_unit_id:
            Unit.objects.filter(pk=department.revenue_unit_id, organization__isnull=True).update(organization=organization)


class Migration(migrations.Migration):
    dependencies = [('workforce', '0037_separate_headcount_recruitment')]
    operations = [
        migrations.AddField(model_name='staffingdepartment', name='organization',
            field=models.OneToOneField(blank=True, editable=False, null=True,
                on_delete=django.db.models.deletion.PROTECT, related_name='staffing_department',
                to='workforce.organization', verbose_name='核算组织')),
        migrations.RunPython(link_organizations, migrations.RunPython.noop),
    ]
