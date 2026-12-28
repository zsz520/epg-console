"""Shared, persistent task configuration; legacy environment values seed it once."""
import os
from django.core.cache import cache
from .models import RuntimeConfig

CONFIG_CACHE_KEY = 'runtime-config:v1'
CONFIG_CACHE_TIMEOUT = 300


def env_int(name, default, minimum, maximum):
    try:
        return max(minimum, min(maximum, int(os.getenv(name, default))))
    except ValueError:
        return default


def _config_data(config):
    return {
        field.attname: getattr(config, field.attname)
        for field in RuntimeConfig._meta.concrete_fields
    }


def clear_config_cache(*_args, **_kwargs):
    try:
        cache.delete(CONFIG_CACHE_KEY)
    except Exception:
        pass


def get_config():
    try:
        data = cache.get(CONFIG_CACHE_KEY)
    except Exception:
        data = None
    if isinstance(data, dict):
        return RuntimeConfig(**data)
    config, _ = RuntimeConfig.objects.get_or_create(pk=1, defaults={
        'interval_seconds': env_int('CRAWL_INTERVAL_SECONDS', 21600, 60, 2592000),
        'task_timeout_seconds': env_int('CRAWL_TIMEOUT_SECONDS', 3600, 10, 86400),
        'source_timeout_seconds': env_int('CATALOG_SOURCE_TIMEOUT_SECONDS', 120, 5, 3600),
        'crawl_on_start': os.getenv('CRAWL_ON_START', 'true').lower() != 'false',
    })
    try:
        cache.set(CONFIG_CACHE_KEY, _config_data(config), CONFIG_CACHE_TIMEOUT)
    except Exception:
        pass
    return config
