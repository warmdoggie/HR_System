"""Run the HR project against its standalone 2026 practice database."""

import os
from pathlib import Path
import shutil
import sys


PACKAGE = Path(__file__).resolve().parent
PROJECT = PACKAGE.parents[1]
BASELINE = PACKAGE / 'baseline.sqlite3'
WORKING = PROJECT / 'tmp' / PACKAGE.name / 'practice.sqlite3'


def configure(database):
    sys.path.insert(0, str(PROJECT))
    os.environ.pop('POSTGRES_HOST', None)
    os.environ.update(
        DJANGO_SETTINGS_MODULE='config.settings',
        DJANGO_DEBUG='1',
        DJANGO_SECRET_KEY='local-harbor-hr-practice-2026',
        DJANGO_ALLOWED_HOSTS='127.0.0.1,localhost,testserver',
        SHARED_TEST_DATA='0',
        FULL_TRIAL_ACCESS='0',
    )
    from django.conf import settings
    settings.DATABASES['default']['NAME'] = database
    settings.SESSION_COOKIE_NAME = 'hr_year_start_session'
    settings.CSRF_COOKIE_NAME = 'hr_year_start_csrf'
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    settings.SECURE_SSL_REDIRECT = False


def main():
    reset = sys.argv[1:] == ['--fresh']
    if sys.argv[1:] and not reset:
        raise SystemExit('Usage: sandbox.py [--fresh]')
    working = WORKING
    if reset:
        from datetime import datetime
        working = WORKING.with_name(f'practice-{datetime.now():%Y%m%d-%H%M%S-%f}.sqlite3')
    working.parent.mkdir(parents=True, exist_ok=True)
    if not working.exists():
        shutil.copyfile(BASELINE, working)
    configure(working)
    from django.core.management import execute_from_command_line
    print(f'Practice database: {working}', flush=True)
    execute_from_command_line(['manage.py', 'runserver', '127.0.0.1:8766', '--noreload'])


if __name__ == '__main__':
    main()
