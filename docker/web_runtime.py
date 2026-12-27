"""Container web process layout: Nginx front, Gunicorn over a Unix socket."""
import os
from pathlib import Path


NGINX_RUNTIME = Path('/tmp/epg-nginx')
BACKEND_SOCKET = NGINX_RUNTIME / 'gunicorn.sock'
BACKEND_BIND = f'unix:{BACKEND_SOCKET}'
DEFAULT_WORKERS = 2
DEFAULT_THREADS = 4


def _bounded_env(name, default, minimum, maximum):
    try:
        value = int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def web_process_counts():
    return (
        _bounded_env('EPG_WEB_WORKERS', DEFAULT_WORKERS, 1, 8),
        _bounded_env('EPG_WEB_THREADS', DEFAULT_THREADS, 1, 32),
    )


def prepare_runtime(root=NGINX_RUNTIME):
    for name in ('', 'client_body', 'proxy', 'fastcgi', 'uwsgi', 'scgi'):
        path = Path(root) / name if name else Path(root)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)


def web_commands():
    workers, threads = web_process_counts()
    backend = [
        'gunicorn',
        'epg.wsgi:application',
        '--bind',
        BACKEND_BIND,
        '--workers',
        str(workers),
        '--threads',
        str(threads),
        '--keep-alive',
        '30',
        '--timeout',
        '120',
        '--error-logfile',
        '-',
    ]
    frontend = [
        '/usr/sbin/nginx',
        '-c',
        '/app/docker/nginx.conf',
        '-p',
        str(NGINX_RUNTIME),
        '-g',
        'daemon off;',
    ]
    return [backend, frontend]
