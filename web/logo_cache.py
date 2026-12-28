"""Shared cache for channel-name to logo mappings."""
from types import SimpleNamespace

from django.core.cache import cache

from .catalog import name_key
from .models import LogoMapping

CACHE_KEY = 'logo-mappings:v1'
CACHE_TIMEOUT = 300


def clear_logo_mapping_cache(*_args, **_kwargs):
    try:
        cache.delete(CACHE_KEY)
    except Exception:
        pass


def _load():
    rows = list(
        LogoMapping.objects.exclude(logo_url='')
        .only('pk', 'channel_name', 'normalized_name', 'logo_url')
        .order_by('pk')
    )
    data = {
        'rows': [
            {
                'pk': row.pk,
                'channel_name': row.channel_name,
                'normalized_name': row.normalized_name,
                'logo_url': row.logo_url,
            }
            for row in rows
        ],
        'by_name': {row.normalized_name: row.logo_url for row in rows},
    }
    try:
        cache.set(CACHE_KEY, data, CACHE_TIMEOUT)
    except Exception:
        pass
    return data


def _data():
    try:
        cached = cache.get(CACHE_KEY)
    except Exception:
        cached = None
    return cached if isinstance(cached, dict) else _load()


def mapping_logo(name):
    key = name_key(name)
    if not key:
        return ''
    return _data().get('by_name', {}).get(key, '')


def fuzzy_rows():
    return [SimpleNamespace(**row) for row in _data().get('rows', [])]
