import re
import threading
import time


DEFAULTS = {
    'epg_prefix': 'epg',
    'web_prefix': 'web',
    'admin_prefix': 'admin',
}
PATH_KEYS = tuple(DEFAULTS)
RESERVED = {'api', 'static', 'logo', 'healthz'}
_PREFIX = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$')
_LOCK = threading.RLock()
_ACTIVE = dict(DEFAULTS)
_LAST_CHECK = 0.0


def validate_prefix(value):
    text = str(value or '').strip().strip('/')
    if not _PREFIX.fullmatch(text):
        raise ValueError(
            '访问路径只能填写 1–40 位字母、数字、下划线或横线，不能包含其他斜杠。'
        )
    if text.casefold() in RESERVED:
        raise ValueError(f'访问路径 {text} 为系统保留路径，请换一个名称。')
    return text


def configured_prefixes():
    try:
        from .options import options
        raw = options()
    except Exception:
        with _LOCK:
            return dict(_ACTIVE)
    result = {}
    used = set()
    for key, default in DEFAULTS.items():
        try:
            value = validate_prefix(raw.get(key, default))
        except ValueError:
            value = default
        if value.casefold() in used:
            value = default
            suffix = 2
            while value.casefold() in used:
                value = f'{default}-{suffix}'
                suffix += 1
        used.add(value.casefold())
        result[key] = value
    return result


def active_prefixes():
    with _LOCK:
        return dict(_ACTIVE)


def reload_urls(prefixes=None):
    global _LAST_CHECK
    with _LOCK:
        prefixes = dict(prefixes or configured_prefixes())
        from epg import docker_urls, urls
        urls.configure(prefixes)
        docker_urls.configure(prefixes)
        from django.urls import clear_url_caches
        clear_url_caches()
        _ACTIVE.clear()
        _ACTIVE.update(prefixes)
        _LAST_CHECK = time.monotonic()


def ensure_configured(force=False):
    global _LAST_CHECK
    now = time.monotonic()
    if not force and _LAST_CHECK and now - _LAST_CHECK < 5:
        return
    _LAST_CHECK = now
    prefixes = configured_prefixes()
    with _LOCK:
        if prefixes != _ACTIVE:
            reload_urls(prefixes)
