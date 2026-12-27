"""Container web process layout: Nginx front, Gunicorn over a Unix socket."""
from pathlib import Path


NGINX_RUNTIME = Path('/tmp/epg-nginx')
BACKEND_SOCKET = NGINX_RUNTIME / 'gunicorn.sock'
BACKEND_BIND = f'unix:{BACKEND_SOCKET}'


def prepare_runtime(root=NGINX_RUNTIME):
    for name in ('', 'client_body', 'proxy', 'fastcgi', 'uwsgi', 'scgi'):
        path = Path(root) / name if name else Path(root)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)


def web_commands():
    backend = [
        'gunicorn',
        'epg.wsgi:application',
        '--bind',
        BACKEND_BIND,
        '--workers',
        '1',
        '--threads',
        '8',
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
