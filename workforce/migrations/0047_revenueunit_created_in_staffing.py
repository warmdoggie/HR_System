from django.db import migrations, models


def mark_directory_teams(apps, schema_editor):
    db = schema_editor.connection.alias
    batches = apps.get_model('workforce', 'ImportBatch')._base_manager.using(db)
    units = apps.get_model('workforce', 'RevenueUnit')._base_manager.using(db)
    for company_id, metadata in batches.filter(kind='staffing_directory', committed=True).values_list(
            'company_id', 'metadata').iterator():
        new_names = {name for name, choice in metadata.get('matches', {}).items() if choice == 'new'}
        ids = {row['team_id'] for row in metadata.get('preview', []) if row['team'] in new_names}
        if ids:
            units.filter(company_id=company_id, is_team=True, pk__in=ids).update(created_in_staffing=True)


class Migration(migrations.Migration):
    dependencies = [('workforce', '0046_staffing_directory_confirmation')]
    operations = [
        migrations.AddField(
            model_name='revenueunit', name='created_in_staffing',
            field=models.BooleanField('从编制名单登记', default=False, editable=False)),
        migrations.RunPython(mark_directory_teams, migrations.RunPython.noop),
    ]
