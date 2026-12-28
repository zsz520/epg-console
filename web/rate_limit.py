"""Per-minute quotas with Redis acceleration and database fallback."""
import hashlib
import time

from django.conf import settings
from django.db.models import F

_last_prune = 0
_AUTO = object()
_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


def _redis_client():
    if not getattr(settings, 'EPG_REDIS_RATE_LIMIT', False):
        return None
    backend = str(settings.CACHES.get('default', {}).get('BACKEND', '')).lower()
    if 'redis' not in backend:
        return None
    try:
        from django_redis import get_redis_connection
        return get_redis_connection('default')
    except Exception:
        return None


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
    if cache is _AUTO:
        client = _redis_client()
        if client is not None:
            prefix = getattr(settings, 'EPG_REDIS_PREFIX', 'epg-console') or 'epg-console'
            key = f'{prefix}:rate:{scope}:{identity_hash}:{minute}'
            try:
                count = client.register_script(_SCRIPT)(keys=[key], args=[120])
                if count is not None:
                    return int(count) <= limit, retry
            except Exception:
                pass
    elif cache is not None:
        key = f'rate:{scope}:{identity_hash}:{minute}'
        count = _redis_count(cache, key)
        if count is not None:
            return count <= limit, retry
    allowed = _database_consume(scope, identity_hash, minute, limit, now)
    return allowed, retry
