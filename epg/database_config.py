"""Build Django's default database configuration from a deployment URL."""
import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


def _bounded_int(value, default, minimum, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def build_database(env=None, data_dir=None):
    env = os.environ if env is None else env
    data_dir = Path(data_dir or env.get('EPG_DATA_DIR', '/data'))
    url = (env.get('EPG_DATABASE_URL') or env.get('DATABASE_URL') or '').strip()
    host = (env.get('EPG_DB_HOST') or '').strip()
    if not url and not host:
        return {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': env.get('EPG_DATABASE_PATH', str(data_dir / 'epg.sqlite3')),
            'OPTIONS': {'timeout': 60},
        }
    if url:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ('postgres', 'postgresql'):
            raise ValueError('EPG_DATABASE_URL 仅支持 postgres:// 或 postgresql:// 连接。')
        if not parts.hostname or not parts.path.strip('/'):
            raise ValueError('PostgreSQL 地址必须包含主机和数据库名。')
        name = unquote(parts.path.strip('/'))
        user = unquote(parts.username or '')
        password = unquote(parts.password or '')
        host = parts.hostname
        port = str(parts.port or 5432)
        query = parse_qs(parts.query)
    else:
        name = (env.get('EPG_DB_NAME') or '').strip()
        if not name:
            raise ValueError('使用分项环境变量时，PostgreSQL 必须设置 EPG_DB_NAME。')
        user = env.get('EPG_DB_USER') or ''
        password = env.get('EPG_DB_PASSWORD') or ''
        port = str(env.get('EPG_DB_PORT') or 5432)
        query = {}

    def option(name, default=''):
        return (query.get(name) or [default])[0]

    options = {
        'application_name': option('application_name', 'epg-console')[:63],
        'connect_timeout': _bounded_int(
            option('connect_timeout', env.get('EPG_DB_CONNECT_TIMEOUT', 5)),
            5,
            1,
            60,
        ),
    }
    sslmode = option('sslmode', env.get('EPG_DB_SSLMODE', ''))
    if sslmode:
        options['sslmode'] = sslmode
    return {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': name,
        'USER': user,
        'PASSWORD': password,
        'HOST': host,
        'PORT': port,
        'CONN_MAX_AGE': _bounded_int(
            env.get('EPG_DB_CONN_MAX_AGE', 60),
            60,
            0,
            3600,
        ),
        'CONN_HEALTH_CHECKS': True,
        'OPTIONS': options,
    }
