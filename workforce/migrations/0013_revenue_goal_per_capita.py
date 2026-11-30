from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('workforce', '0012_seed_revenue_departments')]

    operations = [
        migrations.AddField(
            model_name='revenuegoal',
            name='per_capita_value',
            field=models.DecimalField('人均营收目标（元/人）', max_digits=16, decimal_places=2,
                                      null=True, blank=True),
        ),
        migrations.AddConstraint(
            model_name='revenuegoal',
            constraint=models.CheckConstraint(
                condition=models.Q(per_capita_value__gte=0) | models.Q(per_capita_value__isnull=True),
                name='nonnegative_revenue_per_capita',
            ),
        ),
    ]
