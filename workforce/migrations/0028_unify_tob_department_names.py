from django.db import migrations


def unify_names(apps, schema_editor):
    Unit = apps.get_model('workforce', 'RevenueUnit')
    Department = apps.get_model('workforce', 'StaffingDepartment')
    alias = schema_editor.connection.alias
    for old, new in [('包材业务组', '国际站包材项目部'), ('欧亚与亚太业务组', '欧亚组')]:
        units = Unit.objects.using(alias).filter(is_team=False, parent__is_team=True,
            parent__name='义乌 toB', name=old)
        for unit in units:
            unit.name = new
            unit.save(using=alias, update_fields=['name'])
            Department.objects.using(alias).filter(revenue_unit_id=unit.pk).update(name=new)


class Migration(migrations.Migration):
    dependencies = [('workforce', '0027_tob_product_revenue_departments')]
    operations = [migrations.RunPython(unify_names, migrations.RunPython.noop)]
