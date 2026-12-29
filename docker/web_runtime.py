"""Container web process layout: Nginx front, Gunicorn over a Unix socket."""
import os
from pathlib import Path
import re
import math


# Private mode-0700 directory owned by the container application user.
NGINX_RUNTIME = Path('/tmp/epg-nginx')  # nosec B108
NGINX_CONFIG = NGINX_RUNTIME / 'nginx.conf'
BACKEND_SOCKET = NGINX_RUNTIME / 'gunicorn.sock'
BACKEND_BIND = f'unix:{BACKEND_SOCKET}'
DEFAULT_WORKERS = 2
DEFAULT_THREADS = 4
MAX_WORKERS = 32


def _quota_cores(quota, period):
    quota = int(quota)
    period = int(period)
    if quota <= 0 or period <= 0:
        return None
    return max(1, math.ceil(quota / period))


def available_cpu_count():
    counts = []
    try:
        counts.append(len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        if os.cpu_count():
            counts.append(os.cpu_count())
    try:
        quota, period = Path('/sys/fs/cgroup/cpu.max').read_text(
            encoding='utf-8'
        ).split()
        if quota != 'max':
            cores = _quota_cores(quota, period)
            if cores:
                counts.append(cores)
    except (OSError, ValueError):
        pass
    try:
        quota = int(Path(
            '/sys/fs/cgroup/cpu/cpu.cfs_quota_us'
        ).read_text(encoding='utf-8').strip())
        period = int(Path(
            '/sys/fs/cgroup/cpu/cpu.cfs_period_us'
        ).read_text(encoding='utf-8').strip())
        cores = _quota_cores(quota, period)
        if cores:
            counts.append(cores)
    except (OSError, ValueError):
        pass
    return max(1, min(counts)) if counts else 1


def default_web_workers():
    return min(MAX_WORKERS, available_cpu_count() * 2 + 1)


def persistent_static_root(data_root, code_root=None):
    """Use code-updated static files only when the running app was hot-updated."""
    data_root = Path(data_root)
    code_root = Path(code_root or os.getenv('EPG_CODE_ROOT') or '/app')
    candidate = data_root / 'staticfiles'
    if (
        (code_root / '.code-update.json').is_file()
        and (candidate / 'staticfiles.json').is_file()
    ):
        return candidate
    return None


def _bounded_env(name, default, minimum, maximum):
    try:
        value = int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def web_process_counts():
    workers = os.getenv('EPG_WEB_WORKERS', 'auto').strip().lower()
    if not workers or workers == 'auto':
        count = default_web_workers()
    else:
        count = _bounded_env('EPG_WEB_WORKERS', DEFAULT_WORKERS, 1, MAX_WORKERS)
    return count, _bounded_env('EPG_WEB_THREADS', DEFAULT_THREADS, 1, 32)


def prepare_runtime(root=NGINX_RUNTIME):
    root = Path(root)
    for name in ('', 'client_body', 'proxy', 'fastcgi', 'uwsgi', 'scgi'):
        path = Path(root) / name if name else Path(root)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    code_root = Path(os.getenv('EPG_CODE_ROOT') or '/app')
    config = (code_root / 'docker' / 'nginx.conf').read_text(encoding='utf-8')
    static_root = (os.getenv('EPG_STATIC_ROOT') or '/app/staticfiles').rstrip('/')
    config, replaced = re.subn(
        r'alias\s+/app/staticfiles/;',
        f'alias {static_root}/;',
        config,
    )
    if not replaced:
        raise RuntimeError('nginx 配置缺少 /static/ 静态目录映射。')
    (root / 'nginx.conf').write_text(config, encoding='utf-8')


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
        str(NGINX_CONFIG),
        '-p',
        str(NGINX_RUNTIME),
        '-g',
        'daemon off;',
    ]
    return [backend, frontend]
