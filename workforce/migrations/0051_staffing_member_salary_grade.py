from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('workforce', '0049_dated_financial_records')]

    operations = [
        migrations.AddField(
            model_name='staffingmember',
            name='salary_grade',
            field=models.CharField('薪酬职级', max_length=30, blank=True),
        ),
    ]
