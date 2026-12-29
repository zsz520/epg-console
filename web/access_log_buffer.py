"""Queue web access logs in Redis and flush them to the database in batches."""
import ipaddress
import json
import os
import threading
import time
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

QUEUE_SUFFIX = 'access-log:queue'
LOCK_SUFFIX = 'access-log:flush-lock'
FLUSH_INTERVAL = 1.0
DEFAULT_BATCH = 500

_last_flush = 0.0
_background_started = False


def _key(suffix):
    prefix = getattr(settings, 'EPG_REDIS_PREFIX', 'epg-console') or 'epg-console'
    return f'{prefix}:{suffix}'


def _client():
    if not getattr(settings, 'EPG_REDIS_ENABLED', False):
        return None
    backend = str(settings.CACHES.get('default', {}).get('BACKEND', '')).lower()
    if 'redis' not in backend:
        return None
    try:
        from django_redis import get_redis_connection
        return get_redis_connection('default')
    except Exception:
        return None


def _normalize_ip(value):
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(str(value)))
    except ValueError:
        return None


def _data(item):
    try:
        data = json.loads(item)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _row(data):
    from .models import WebAccessLog
    if not isinstance(data, dict):
        return None
    created = data.get('created_at')
    try:
        created = datetime.fromisoformat(created) if isinstance(created, str) else None
    except ValueError:
        created = None
    if created is None:
        created = timezone.now()
    elif timezone.is_naive(created):
        created = timezone.make_aware(created)
    try:
        status = max(0, min(65535, int(data.get('status') or 0)))
        duration = max(0, int(data.get('duration_ms') or 0))
    except (TypeError, ValueError):
        return None
    return WebAccessLog(
        created_at=created,
        method=str(data.get('method') or '')[:12],
        path=str(data.get('path') or '')[:500],
        status=status,
        duration_ms=duration,
        ip=_normalize_ip(data.get('ip')),
        username=str(data.get('username') or '')[:150],
        user_agent=str(data.get('user_agent') or '')[:300],
    )


def enqueue(entry, max_rows):
    """Return True when queued in Redis, otherwise let the caller write DB."""
    client = _client()
    if client is None:
        return False
    try:
        payload = json.dumps(entry, ensure_ascii=False, separators=(',', ':'))
        key = _key(QUEUE_SUFFIX)
        pipe = client.pipeline(transaction=False)
        pipe.rpush(key, payload)
        pipe.ltrim(key, -max(1, int(max_rows)), -1)
        pipe.execute()
    except Exception:
        return False
    if os.getenv('EPG_ACCESS_LOG_BACKGROUND') != '1':
        maybe_flush(client)
    return True


def maybe_flush(client=None, *, force=False, batch_size=DEFAULT_BATCH, max_batches=4):
    global _last_flush
    now = time.monotonic()
    if not force and now - _last_flush < FLUSH_INTERVAL:
        return 0
    _last_flush = now
    client = client or _client()
    if client is None:
        return 0
    try:
        lock = client.lock(_key(LOCK_SUFFIX), timeout=15, blocking=False)
        if not lock.acquire(blocking=False):
            return 0
    except Exception:
        return 0
    flushed = 0
    try:
        from .models import WebAccessLog
        from .public_stats import record_entries
        key = _key(QUEUE_SUFFIX)
        for _ in range(max_batches):
            raw = client.lrange(key, 0, batch_size - 1)
            if not raw:
                break
            decoded = []
            rows = []
            for item in raw:
                data = _data(item)
                if data is None:
                    continue
                decoded.append(data)
                row = _row(data)
                if row is not None:
                    rows.append(row)
            if rows or decoded:
                with transaction.atomic():
                    if rows:
                        WebAccessLog.objects.bulk_create(rows, batch_size=batch_size)
                    record_entries(decoded)
            if rows:
                flushed += len(rows)
            client.ltrim(key, len(raw), -1)
            if len(raw) < batch_size:
                break
    except Exception:
        return flushed
    finally:
        try:
            lock.release()
        except Exception:
            pass
    return flushed


def flush_now():
    return maybe_flush(force=True)


def _background_loop(stop):
    while not stop.wait(FLUSH_INTERVAL):
        try:
            maybe_flush(force=True)
        except Exception:
            pass


def start_background_flush():
    global _background_started
    if _background_started or not getattr(settings, 'EPG_REDIS_ENABLED', False):
        return False
    stop = threading.Event()
    thread = threading.Thread(
        target=_background_loop,
        args=(stop,),
        name='epg-access-log-flush',
        daemon=True,
    )
    thread.start()
    _background_started = True
    return True
