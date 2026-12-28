"""Per-minute quotas with Redis acceleration and database fallback."""
import hashlib
import time

from django.conf import settings
from django.db.models import F

_last_prune = 0
_AUTO = object()


def _redis_cache():
    if not getattr(settings, 'EPG_REDIS_RATE_LIMIT', False):
        return None
    backend = str(settings.CACHES.get('default', {}).get('BACKEND', '')).lower()
    if 'redis' not in backend:
        return None
    from django.core.cache import caches
    return caches['default']


def _redis_count(cache, key, timeout=120):
    try:
        added = cache.add(key, 1, timeout=timeout)
    except Exception:
        return None
    if added is True:
        return 1
    if added is None:
        return None
    try:
        count = cache.incr(key)
    except Exception:
        count = None
    if count is None:
        try:
            added = cache.add(key, 1, timeout=timeout)
        except Exception:
            return None
        return 1 if added is True else None
    try:
        return int(count)
    except (TypeError, ValueError):
        return None


def _database_consume(scope, identity, minute, limit, now):
    from .models import ApiRateBucket
    global _last_prune
    row, _ = ApiRateBucket.objects.get_or_create(
        scope=scope,
        identity=identity,
        minute=minute,
    )
    changed = ApiRateBucket.objects.filter(
        pk=row.pk,
        count__lt=limit,
    ).update(count=F('count') + 1)
    if now - _last_prune >= 60:
        ApiRateBucket.objects.filter(minute__lt=minute - 2).delete()
        _last_prune = now
    return bool(changed)


def consume(scope, identity, limit, *, now=None, cache=_AUTO):
    now = time.time() if now is None else float(now)
    minute = int(now // 60)
    retry = max(1, 60 - int(now % 60))
    limit = max(1, int(limit))
    identity_hash = hashlib.sha256(str(identity).encode()).hexdigest()
    selected = _redis_cache() if cache is _AUTO else cache
    if selected is not None:
        key = f'rate:{scope}:{identity_hash}:{minute}'
        count = _redis_count(selected, key)
        if count is not None:
            return count <= limit, retry
    allowed = _database_consume(scope, identity_hash, minute, limit, now)
    return allowed, retry
