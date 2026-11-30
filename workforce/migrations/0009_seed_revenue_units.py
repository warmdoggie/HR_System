from django.db import migrations


def seed_revenue_units(apps, schema_editor):
    alias = schema_editor.connection.alias if schema_editor else 'default'
    Unit = apps.get_model('workforce', 'RevenueUnit')
    Goal = apps.get_model('workforce', 'RevenueGoal')
    Target = apps.get_model('workforce', 'Target')
    for name in ['义乌 toB', '义乌 toC', '杭州']:
        team, _ = Unit.objects.using(alias).get_or_create(name=name, is_team=True)
        if name == '杭州':
            for department in ['自营', 'BD']:
                Unit.objects.using(alias).get_or_create(name=department, parent=team)
    for target in Target.objects.using(alias).filter(metric='revenue').select_related('organization'):
        unit, _ = Unit.objects.using(alias).get_or_create(
            organization_id=target.organization_id, defaults={'name': target.organization.name})
        Goal.objects.using(alias).get_or_create(unit=unit, period_id=target.period_id,
            defaults={'value': target.value, 'basis': target.basis})


class Migration(migrations.Migration):
    dependencies = [('workforce', '0008_revenue_goals')]
    operations = [migrations.RunPython(seed_revenue_units, migrations.RunPython.noop)]
