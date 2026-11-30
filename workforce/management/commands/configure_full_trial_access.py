from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from workforce.full_trial_access import enable_full_trial_access, revoke_full_trial_access
from workforce.models import AccountApplication


class Command(BaseCommand):
    help = '为已审核且启用的试用账号开放所有公司和管理员操作；支持按审计记录恢复原授权。'

    def add_arguments(self, parser):
        parser.add_argument('--revoke', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        if options['revoke']:
            count = revoke_full_trial_access()
            self.stdout.write(f'已恢复 {count} 次试用授权变更。请同时关闭 FULL_TRIAL_ACCESS，停止后续自动开通。')
            return
        if not settings.FULL_TRIAL_ACCESS:
            raise CommandError('须先启用 FULL_TRIAL_ACCESS=1。')
        applications = AccountApplication.objects.filter(status='approved', user__is_active=True).select_related('user')
        count = sum(enable_full_trial_access(application.user) for application in applications)
        self.stdout.write(f'已更新 {count} 个已审核通过且启用的试用账号。')
