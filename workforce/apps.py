from django.apps import AppConfig


class WorkforceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'workforce'
    verbose_name = '基础资料'

    def ready(self):
        from . import company_signals
