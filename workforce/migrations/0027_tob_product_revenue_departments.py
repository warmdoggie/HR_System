from django.db import migrations


def link_product_departments(apps, schema_editor):
    Unit = apps.get_model('workforce', 'RevenueUnit')
    Department = apps.get_model('workforce', 'StaffingDepartment')
    alias = schema_editor.connection.alias
    team = Unit.objects.using(alias).filter(is_team=True, name='义乌 toB').first()
    if team is None:
        return
    for name in ['产品法规部', '产品研发部', '产品开发部']:
        department, _ = Department.objects.using(alias).get_or_create(team_id=team.pk, name=name,
            defaults=dict(group='产品项目事业部', method='ratio'))
        if department.revenue_unit_id:
            continue
        unit, _ = Unit.objects.using(alias).get_or_create(parent_id=team.pk, name=name)
        department.revenue_unit_id = unit.pk
        department.save(using=alias, update_fields=['revenue_unit'])


class Migration(migrations.Migration):
    dependencies = [('workforce', '0026_correct_legacy_staffing_approvals')]
    operations = [migrations.RunPython(link_product_departments, migrations.RunPython.noop)]
