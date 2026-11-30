from django.db import migrations


def seed(apps, schema_editor):
    Category = apps.get_model('workforce', 'CostCategory')
    Item = apps.get_model('workforce', 'CostItem')
    for category in Category.objects.using(schema_editor.connection.alias).filter(code__in=['2', '3']):
        Item.objects.using(schema_editor.connection.alias).get_or_create(
            company_id=category.company_id, code=f'{category.code}-P',
            defaults={'name': '个人社保' if category.code == '2' else '个人公积金',
                'category_id': category.pk, 'company_borne': False})


class Migration(migrations.Migration):
    dependencies = [('workforce', '0044_personal_contributions')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
