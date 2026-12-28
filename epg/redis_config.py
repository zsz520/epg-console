"""Optional Redis cache, session, and rate-limit configuration."""
import os
from urllib.parse import quote, urlsplit

_TRUE = {'1', 'true', 'yes', 'on'}
_FALSE = {'0', 'false', 'no', 'off'}


def _truthy(value, default=False):
    if value is None:
        return default
    text = str(value).strip().lower()
    if not text:
        return default
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def _bounded_int(value, default, minimum, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _validate_url(url):
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ('redis', 'rediss', 'unix'):
        raise ValueError('EPG_REDIS_URL 仅支持 redis://、rediss:// 或 unix:// 连接。')
    if scheme == 'unix':
        if not parts.path:
            raise ValueError('Redis Unix Socket 地址必须包含路径。')
    elif not parts.hostname:
        raise ValueError('Redis 地址必须包含主机名。')
    try:
        parts.port
    except ValueError:
        raise ValueError('Redis 地址端口无效。') from None
    return url


def redis_url(env=None):
    env = os.environ if env is None else env
    raw = (env.get('EPG_REDIS_URL') or env.get('REDIS_URL') or '').strip()
    if raw:
        return _validate_url(raw)
    host = (env.get('EPG_REDIS_HOST') or '').strip()
    if not host:
        return ''
    if '://' in host or any(char in host for char in '/?#@'):
        raise ValueError('EPG_REDIS_HOST 只填写主机名，完整地址请使用 EPG_REDIS_URL。')
    scheme = 'rediss' if _truthy(env.get('EPG_REDIS_SSL'), False) else 'redis'
    port = _bounded_int(env.get('EPG_REDIS_PORT'), 6379, 1, 65535)
    db = _bounded_int(env.get('EPG_REDIS_DB'), 0, 0, 1024)
    username = str(env.get('EPG_REDIS_USERNAME') or '')
    password = str(env.get('EPG_REDIS_PASSWORD') or '')
    auth = ''
    if username or password:
        auth = quote(username, safe='')
        if password:
            auth += ':' + quote(password, safe='')
        auth += '@'
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    return _validate_url(f'{scheme}://{auth}{host}:{port}/{db}')


def _prefix(env=None):
    env = os.environ if env is None else env
    return str(env.get('EPG_REDIS_PREFIX') or 'epg-console').strip()[:64] or 'epg-console'


def build_caches(env=None):
    env = os.environ if env is None else env
    url = redis_url(env)
    if not url:
        return {
            'default': {
                'BACKEND': 'django.core.cache.backends.dummy.DummyCache',
            }
        }
    prefix = _prefix(env)
    connect_timeout = _bounded_int(env.get('EPG_REDIS_CONNECT_TIMEOUT'), 2, 1, 60)
    socket_timeout = _bounded_int(env.get('EPG_REDIS_SOCKET_TIMEOUT'), 2, 1, 60)
    max_connections = _bounded_int(env.get('EPG_REDIS_MAX_CONNECTIONS'), 128, 1, 4096)
    return {
        'default': {
            'BACKEND': 'django_redis.cache.RedisCache',
            'LOCATION': url,
            'KEY_PREFIX': prefix,
            'TIMEOUT': 300,
            'OPTIONS': {
                'IGNORE_EXCEPTIONS': True,
                'SOCKET_CONNECT_TIMEOUT': connect_timeout,
                'SOCKET_TIMEOUT': socket_timeout,
                'CONNECTION_POOL_KWARGS': {
                    'max_connections': max_connections,
                    'retry_on_timeout': False,
                    'health_check_interval': 30,
                },
            },
        }
    }


def build_settings(env=None):
    env = os.environ if env is None else env
    url = redis_url(env)
    enabled = bool(url)
    prefix = _prefix(env)
    sessions = enabled and _truthy(env.get('EPG_REDIS_SESSIONS'), True)
    rate_limit = enabled and _truthy(env.get('EPG_REDIS_RATE_LIMIT'), True)
    return {
        'CACHES': build_caches(env),
        'EPG_REDIS_ENABLED': enabled,
        'EPG_REDIS_PREFIX': prefix,
        'EPG_REDIS_RATE_LIMIT': rate_limit,
        'SESSION_ENGINE': (
            'django.contrib.sessions.backends.cache'
            if sessions
            else 'django.contrib.sessions.backends.db'
        ),
        'SESSION_CACHE_ALIAS': 'default',
    }


def runtime_summary():
    from django.conf import settings
    enabled = bool(getattr(settings, 'EPG_REDIS_ENABLED', False))
    return {
        'enabled': enabled,
        'cache_backend': 'redis' if enabled else 'dummy',
        'session_backend': (
            'redis'
            if getattr(settings, 'SESSION_ENGINE', '').endswith('.cache')
            else 'database'
        ),
        'rate_limit_backend': (
            'redis'
            if getattr(settings, 'EPG_REDIS_RATE_LIMIT', False)
            else 'database'
        ),
    }
