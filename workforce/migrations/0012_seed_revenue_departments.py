from django.db import migrations, models


def seed_departments(apps, schema_editor):
    Unit = apps.get_model('workforce', 'RevenueUnit')
    units = Unit.objects.using(schema_editor.connection.alias)
    departments = {
        '义乌 toB': ['美洲业务组', '欧洲业务组', '欧亚与亚太业务组', '包材业务组',
                   '国际站现货轻定制组', '中东业务组', '国际站渠道部'],
        '义乌 toC': ['亚马逊渠道部', 'TikTok渠道部', 'Temu渠道部', '独立站渠道部', '沃尔玛渠道部'],
    }
    for name, names in departments.items():
        team = units.filter(name=name, is_team=True).first()
        if team is None:
            continue
        units.filter(pk=team.pk).update(department_targets_enabled=True)
        for department in names:
            units.get_or_create(name=department, parent=team)


class Migration(migrations.Migration):
    dependencies = [('workforce', '0011_revenue_team_access_and_revisions')]
    operations = [
        migrations.AddField(model_name='revenueunit', name='department_targets_enabled',
            field=models.BooleanField(default=False, editable=False, verbose_name='填写部门营收目标')),
        migrations.RunPython(seed_departments, migrations.RunPython.noop),
    ]
