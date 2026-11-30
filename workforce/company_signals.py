from django.contrib.auth import get_user_model
from django.core.management.color import no_style
from django.db import connections
from django.db.models.signals import post_migrate, post_save
from django.dispatch import receiver

from .company_scope import current_company_id
from .models import AccountApplication, Company, CompanyMembership


@receiver(post_save, sender=get_user_model())
def account_company(sender, instance, created, using, raw=False, **kwargs):
    if created and not raw:
        CompanyMembership.objects.using(using).get_or_create(company_id=current_company_id(), user_id=instance.pk)
    if not raw and instance.is_active:
        from .full_trial_access import enable_full_trial_access
        enable_full_trial_access(instance)


@receiver(post_save, sender=AccountApplication)
def approved_trial_access(sender, instance, raw=False, **kwargs):
    if not raw and instance.status == 'approved':
        from .full_trial_access import enable_full_trial_access
        enable_full_trial_access(instance.user)


@receiver(post_save, sender=Company)
def trial_company_access(sender, instance, raw=False, **kwargs):
    if not raw and instance.is_active:
        from django.conf import settings
        if settings.FULL_TRIAL_ACCESS:
            from .full_trial_access import enable_full_trial_access
            for application in AccountApplication.objects.filter(status='approved', user__is_active=True).select_related('user'):
                enable_full_trial_access(application.user)


@receiver(post_migrate)
def ensure_original_company(sender, using, **kwargs):
    if sender.label != 'workforce':
        return
    company, created = Company.objects.using(using).get_or_create(pk=1, defaults={'name': '原有公司'})
    if created:
        connection = connections[using]
        with connection.cursor() as cursor:
            for sql in connection.ops.sequence_reset_sql(no_style(), [Company]):
                cursor.execute(sql)
