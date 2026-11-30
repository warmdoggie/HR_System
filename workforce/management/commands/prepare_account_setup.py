import hashlib
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from workforce.models import AccountSetup, Audit


class Command(BaseCommand):
    help = '生成一次性管理员设置链接；停用旧演示登录，保留其业务记录。已有正式账号时禁止重新初始化。'

    def add_arguments(self, parser):
        parser.add_argument('--base-url', default='http://127.0.0.1:8088')

    @transaction.atomic
    def handle(self, **options):
        AccountSetup.objects.get_or_create(pk=1)
        setup = AccountSetup.objects.select_for_update().get(pk=1)
        if setup.completed:
            raise CommandError('管理员已设置，不能重复初始化。请使用正常账号管理流程。')
        users = get_user_model().objects
        demo = users.filter(username='hrbp', first_name='HRBP 演示', is_staff=False, is_superuser=False).first() if settings.DEMO_MODE else None
        active = users.filter(is_active=True)
        if demo:
            active = active.exclude(pk=demo.pk)
        if active.exists():
            raise CommandError('已有正式可用账号，禁止通过初始化替换其访问权限。')
        if demo:
            demo.is_active = False
            demo.set_unusable_password()
            demo.save(update_fields=['is_active', 'password'])
        token = secrets.token_urlsafe(32)
        setup.token_digest = hashlib.sha256(token.encode()).hexdigest()
        setup.save(update_fields=['token_digest'])
        Audit.objects.create(action='准备自主设置管理员', detail={'demo_deactivated': demo.pk if demo else None})
        self.stdout.write(options['base_url'].rstrip('/') + '/setup/' + token + '/')
