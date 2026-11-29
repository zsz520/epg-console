import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time

DATA = Path('/data')


def prepare():
    for path in (DATA, DATA / 'download'):
        path.mkdir(parents=True, exist_ok=True)
        if os.geteuid() == 0:
            os.chown(path, -1, 10001)
            path.chmod(path.stat().st_mode | 0o070)
    key = DATA / 'secret-key'
    if not key.exists():
        with open(key, 'x', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
            stream.write(secrets.token_urlsafe(64))
    if os.geteuid() == 0:
        for name in ('secret-key', 'original.sqlite3', 'original.sqlite3-wal',
                     'original.sqlite3-shm', '.initialized', '.job.lock'):
            path = DATA / name
            if path.exists():
                if path.is_symlink():
                    raise RuntimeError('Archive state files cannot be symbolic links.')
                os.chown(path, 10001, 10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
    import django
    django.setup()
    from django.core.management import call_command
    from django.db import connection, transaction
    from django.contrib.auth import get_user_model
    from web.models import Channel
    call_command('migrate', interactive=False, verbosity=0)
    with connection.cursor() as cursor:
        cursor.execute('PRAGMA journal_mode=WAL')
    marker = DATA / '.initialized'
    if not marker.exists():
        with transaction.atomic():
            if not Channel.objects.exists():
                rows = json.loads(Path('/app/docker_archive/channels.json').read_text())
                Channel.objects.bulk_create([Channel(**row) for row in rows])
            User = get_user_model()
            if not User.objects.filter(is_superuser=True).exists():
                User.objects.create_superuser(
                    username=os.getenv('DJANGO_SUPERUSER_USERNAME', 'admin'),
                    password=os.getenv('DJANGO_SUPERUSER_PASSWORD', 'admin'))
        marker.touch()
        print('Original archive initialized with the upstream channel list.', flush=True)
    if not (DATA / 'download' / 'all.xml').exists():
        from .jobs import run
        if run('generate') != 0:
            raise RuntimeError('Initial original XML generation failed.')


def main():
    prepare()
    role = sys.argv[1] if len(sys.argv) > 1 else 'all'
    if role in ('crawl', 'catalog', 'generate'):
        from .jobs import run
        return run(role, sys.argv[2:])
    if role not in ('web', 'all'):
        os.execvp(role, sys.argv[1:])
    command = ['gunicorn', 'epg.wsgi:application', '--bind', '0.0.0.0:8000',
               '--workers', '1', '--threads', '4', '--timeout', '120',
               '--access-logfile', '-', '--error-logfile', '-']
    if role == 'web':
        os.execvp(command[0], command)
    children = [subprocess.Popen(command)]
    if os.getenv('AUTO_CRAWL', '1').lower() not in ('0', 'false', 'off'):
        children.append(subprocess.Popen([sys.executable, '-m', 'docker_archive.jobs', 'scheduler']))
    stopping = False

    def shutdown(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    while not stopping and all(child.poll() is None for child in children):
        time.sleep(.5)
    result = 0 if stopping else 1
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(timeout=20)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    return result


if __name__ == '__main__':
    raise SystemExit(main())
