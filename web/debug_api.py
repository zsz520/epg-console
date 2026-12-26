"""Read-only, scoped diagnostics for AI-assisted debugging.

The API never returns proxy values, environment values, tokens, webhook URLs,
raw task parameters or unredacted logs. It is deliberately read-only and
requires a dedicated ApiAccessKey with allow_debug enabled.
"""
import hashlib
import ipaddress
import logging
import os
import platform
import re
import time
import datetime
from functools import wraps
from pathlib import Path

import django
from django.conf import settings
from django.db import DatabaseError
from django.db.models import Count, F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.cache import patch_vary_headers

from .models import (
    ApiAccessKey,
    ApiRateBucket,
    Channel,
    CrawlFailure,
    Epg,
    SourceEnvironment,
    SourceHealth,
    Task,
)
from .options import options, request_options

logger = logging.getLogger(__name__)
SAFE_CONFIG_KEYS = (
    'debug_api_enabled', 'debug_rate_limit_per_minute',
    'source_concurrency', 'crawl_days', 'export_days', 'recrawl_days',
    'retries', 'retry_delay_seconds', 'fallback', 'quality_check',
    'public_page_size', 'public_show_source', 'public_visible_categories',
    'public_columns_desktop', 'public_columns_mobile',
    'diyp_enabled', 'web_api_enabled', 'export_include_logos', 'export_include_descriptions',
    'export_generator_info_url', 'export_include_placeholder', 'auto_disable_empty_channels',
    'auto_disable_failed_channels', 'auto_disable_failure_days', 'auto_disable_failure_count',
)
SENSITIVE_KEY = re.compile(
    r'(?i)(token|password|passwd|pwd|secret|authorization|cookie|'
    r'proxy|webhook|credential|api[_-]?key|access[_-]?token)'
)


def _json(data, status=200):
    return JsonResponse(
        data,
        status=status,
        json_dumps_params={'ensure_ascii': False},
    )


def _finish(response):
    response['Cache-Control'] = 'private, no-store'
    response['Referrer-Policy'] = 'no-referrer'
    response['X-Content-Type-Options'] = 'nosniff'
    patch_vary_headers(response, ['Authorization', 'X-API-Key'])
    return response


def redact(value, limit=1000):
    text = str(value if value is not None else '')
    text = re.sub(
        r'(?i)(?:socks5h?|https?)://[^\s,;)]+',
        '[地址]',
        text,
    )
    text = re.sub(
        r'(?i)\b[^\s:@/]+:[^\s@/\s]+@(?:\[[0-9a-f:]+\]|[a-z0-9.-]+):\d{2,5}',
        '[代理地址]',
        text,
    )
    text = re.sub(r'(?i)\bBearer\s+[^\s,;]+', 'Bearer ***', text)
    text = re.sub(
        r'(?i)((?:x-api-key|authorization|cookie|set-cookie)\s*[:=]\s*)[^\r\n]+',
        r'\1***',
        text,
    )
    text = re.sub(
        r'(?i)([?&](?:token|key|password|passwd|pwd|secret|sign|signature|'
        r'access_token|api_key)=)[^&\s]+',
        r'\1***',
        text,
    )
    text = re.sub(
        r'(?i)((?:token|password|passwd|pwd|secret|api[_-]?key|'
        r'access[_-]?token|signature|webhook)\s*[=:]\s*)[^\s,;]+',
        r'\1***',
        text,
    )
    text = ''.join(char for char in text if char >= ' ' or char == '\n')
    return text[:limit]


def _safe_value(value, depth=0):
    if depth > 4:
        return '[省略]'
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:40]:
            key_text = redact(key, 80)
            if SENSITIVE_KEY.search(str(key)):
                result[key_text] = '***'
            else:
                result[key_text] = _safe_value(item, depth + 1)
        return result
    if isinstance(value, (list, tuple)):
        return [_safe_value(item, depth + 1) for item in list(value)[:80]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(value, 500)


def _data_dir():
    configured = getattr(settings, 'DATA_DIR', None)
    if configured:
        return Path(configured)
    return Path(os.getenv('EPG_DATA_DIR', '/data'))


def _int_arg(request, name, default, minimum, maximum):
    try:
        value = int(request.GET.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _authorize(request):
    token = request.headers.get('X-API-Key', '').strip()
    authorization = request.headers.get('Authorization', '').strip()
    if not token and authorization.lower().startswith('bearer '):
        token = authorization[7:].strip()
    if not token or len(token) > 256:
        return None, 401
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    key = ApiAccessKey.objects.filter(
        digest=digest,
        enabled=True,
        allow_debug=True,
    ).first()
    if key is None:
        return None, 401
    now = timezone.now()
    ApiAccessKey.objects.filter(pk=key.pk).filter(
        Q(last_used_at__isnull=True)
        | Q(last_used_at__lt=now - datetime.timedelta(minutes=1))
    ).update(last_used_at=now)
    return key, None


def _quota(key, request, opts, scope='debug'):
    limit = max(1, min(100000, int(opts['debug_rate_limit_per_minute'])))
    now = time.time()
    minute = int(now // 60)
    try:
        ip = str(ipaddress.ip_address(request.META.get('REMOTE_ADDR', '')))
    except ValueError:
        ip = 'unknown'
    identity = hashlib.sha256(f'{key.pk}:{ip}'.encode('utf-8')).hexdigest()
    row, _ = ApiRateBucket.objects.get_or_create(
        scope=scope,
        identity=identity,
        minute=minute,
    )
    changed = ApiRateBucket.objects.filter(
        pk=row.pk,
        count__lt=limit,
    ).update(count=F('count') + 1)
    if now % 60 < 2:
        ApiRateBucket.objects.filter(
            scope='debug',
            minute__lt=minute - 2,
        ).delete()
    return bool(changed), 60 - int(now % 60)


def debug_view(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method not in ('GET', 'HEAD'):
            return _finish(_json({'error': '只允许 GET 请求。'}, 405))
        opts = request_options(request)
        if not opts['debug_api_enabled']:
            return _finish(_json({'error': 'AI 调试 API 已关闭。'}, 403))
        try:
            key, error = _authorize(request)
            if key is None:
                response = _json({'error': '需要有效的 AI 调试访问密钥。'}, error)
                if error == 401:
                    response['WWW-Authenticate'] = 'Bearer'
                return _finish(response)
            allowed, retry = _quota(key, request, opts)
            if not allowed:
                response = _json(
                    {'error': '请求过于频繁，请稍后重试。', 'retry_after': retry},
                    429,
                )
                response['Retry-After'] = str(retry)
                return _finish(response)
            result = view(request, *args, **kwargs)
            if isinstance(result, HttpResponse):
                return _finish(result)
            return _finish(_json(result))
        except Http404:
            return _finish(_json({'error': '资源不存在。'}, 404))
        except DatabaseError:
            return _finish(_json({'error': '调试 API 暂不可用。'}, 503))
        except Exception as exc:
            logger.warning('AI debug API failed: %s', type(exc).__name__)
            return _finish(_json({'error': '调试 API 内部错误。'}, 500))
    return wrapped


def _version():
    path = Path(settings.BASE_DIR) / 'VERSION'
    try:
        return path.read_text(encoding='utf-8').strip()
    except OSError:
        return 'unknown'


def _source_counts():
    from .catalog import parse_mapping_entries
    counts = {}
    for channel in Channel.objects.filter(ineed=1, has_epg=1).only('channel_id'):
        try:
            for source, _ in parse_mapping_entries(channel.channel_id):
                counts[source] = counts.get(source, 0) + 1
        except Exception:
            continue
    return counts


def _health_payload(row):
    return {
        'kind': row.kind,
        'success': row.success,
        'checked_at': row.checked_at,
        'last_success_at': row.last_success_at,
        'last_failure_at': row.last_failure_at,
        'success_count': row.success_count,
        'failure_count': row.failure_count,
        'consecutive_failures': row.consecutive_failures,
        'category': row.category,
        'reason': redact(row.reason, 700),
        'context': redact(row.context, 180),
        'duration_ms': row.duration_ms,
    }


def _environment_payload(source_id):
    row = SourceEnvironment.objects.filter(source_id=source_id).first()
    if row is None:
        return {
            'configured': False,
            'proxy_count': 0,
            'extra_env_count': 0,
            'workers': 1,
            'updated_at': None,
        }
    return {
        'configured': bool(row.proxies or row.extra_env or row.workers > 1),
        'proxy_count': len([
            line for line in (row.proxies or '').splitlines() if line.strip()
        ]),
        'extra_env_count': len(row.extra_env or {}),
        'workers': row.workers,
        'updated_at': row.updated_at,
    }


def _source_payload(source, health_by_source, configured):
    health = [
        _health_payload(row)
        for row in health_by_source.get(source.id, [])
    ]
    return {
        'id': source.id,
        'name': source.name,
        'external': bool(source.external),
        'future_days': source.future_days,
        'refresh_seconds': source.refresh_seconds,
        'channels_function': source.channels,
        'epg_function': source.epg,
        'configured_channels': configured.get(source.id, 0),
        'health': health,
        'environment': _environment_payload(source.id),
    }


def _health_map(source_id=None):
    query = SourceHealth.objects.all()
    if source_id:
        query = query.filter(source_id=source_id)
    result = {}
    for row in query.order_by('source_id', 'kind'):
        result.setdefault(row.source_id, []).append(row)
    return result


@debug_view
def status(request):
    today = timezone.localdate()
    heartbeat = _data_dir() / 'worker-heartbeat'
    age = None
    if heartbeat.exists():
        age = max(0, int(time.time() - heartbeat.stat().st_mtime))
    from crawl.source_registry import registry
    sources, source_errors = registry()
    return {
        'version': _version(),
        'python': platform.python_version(),
        'django': django.get_version(),
        'database': {'ok': True},
        'worker': {
            'heartbeat_age_seconds': age,
            'alive': age is not None and age < 30,
        },
        'counts': {
            'channels': Channel.objects.count(),
            'enabled_channels': Channel.objects.filter(ineed=1, has_epg=1).count(),
            'today_programmes': Epg.objects.filter(program_date=today).count(),
            'tasks_queued': Task.objects.filter(status='queued').count(),
            'tasks_running': Task.objects.filter(status='running').count(),
            'tasks_failed_24h': Task.objects.filter(
                status='failed',
                finished_at__gte=timezone.now() - timezone.timedelta(hours=24),
            ).count(),
            'unresolved_failures': CrawlFailure.objects.filter(resolved=False).count(),
            'sources': len(sources),
            'source_errors': len(source_errors),
        },
    }


@debug_view
def sources(request):
    from crawl.source_registry import registry
    registry_sources, _ = registry()
    query = (request.GET.get('q') or '').strip().lower()
    limit = _int_arg(request, 'limit', 100, 1, 200)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = [
        source for source in registry_sources.values()
        if not query or query in source.id.lower() or query in source.name.lower()
    ]
    rows.sort(key=lambda item: item.id)
    page = rows[offset:offset + limit]
    health = _health_map()
    configured = _source_counts()
    return {
        'count': len(rows),
        'limit': limit,
        'offset': offset,
        'results': [
            _source_payload(source, health, configured) for source in page
        ],
    }


@debug_view
def source_detail(request, source_id):
    from crawl.source_registry import registry
    registry_sources, _ = registry()
    source = registry_sources.get(source_id)
    if source is None:
        raise Http404
    health = _health_map(source_id)
    configured = _source_counts()
    recent_tasks = Task.objects.filter(source=source_id).order_by('-pk')[:20]
    return {
        **_source_payload(source, health, configured),
        'health_history': [
            _health_payload(row)
            for row in SourceHealth.objects.filter(source_id=source_id)
            .order_by('-checked_at')[:20]
        ],
        'recent_tasks': [_task_payload(task) for task in recent_tasks],
    }


@debug_view
def channels(request):
    query = (request.GET.get('q') or '').strip()
    source = (request.GET.get('source') or '').strip()
    enabled = (request.GET.get('enabled') or '').strip()
    limit = _int_arg(request, 'limit', 50, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = Channel.objects.all()
    if query:
        rows = rows.filter(
            Q(name__icontains=query)
            | Q(tvg_name__icontains=query)
            | Q(tvg_id__icontains=query)
        )
    if source:
        rows = rows.filter(source=source)
    if enabled in ('0', '1'):
        rows = rows.filter(ineed=int(enabled))
    total = rows.count()
    page = list(rows.order_by('sort_order', 'pk')[offset:offset + limit])
    today = timezone.localdate()
    ids = [str(row.pk) for row in page]
    counts = dict(
        Epg.objects.filter(channel_id__in=ids, program_date=today)
        .values_list('channel_id')
        .annotate(value=Count('pk'))
    )
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [
            {
                'id': row.pk,
                'name': row.name,
                'tvg_name': row.tvg_name,
                'tvg_id': row.tvg_id,
                'categories': row.category_names,
                'source': row.source,
                'enabled': bool(row.ineed),
                'has_epg': bool(row.has_epg),
                'today_programmes': counts.get(str(row.pk), 0),
                'latest_programme_date': row.last_program_date,
                'last_crawl_at': row.last_crawl_dt,
            }
            for row in page
        ],
    }


def _task_payload(task):
    return {
        'id': task.pk,
        'kind': task.kind,
        'kind_label': task.get_kind_display(),
        'source': task.source,
        'source_label': task.source_label,
        'status': task.status,
        'status_label': task.get_status_display(),
        'summary': redact(task.summary, 1000),
        'created_at': task.created_at,
        'started_at': task.started_at,
        'finished_at': task.finished_at,
        'details_count': len(task.details or []),
    }


@debug_view
def tasks(request):
    limit = _int_arg(request, 'limit', 30, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = Task.objects.all()
    status = (request.GET.get('status') or '').strip()
    kind = (request.GET.get('kind') or '').strip()
    source = (request.GET.get('source') or '').strip()
    query = (request.GET.get('q') or '').strip()
    if status:
        rows = rows.filter(status=status)
    if kind:
        rows = rows.filter(kind=kind)
    if source:
        rows = rows.filter(source=source)
    if query:
        rows = rows.filter(
            Q(summary__icontains=query)
            | Q(source__icontains=query)
            | Q(kind__icontains=query)
        )
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [_task_payload(task) for task in page],
    }


@debug_view
def task_detail(request, pk):
    task = Task.objects.filter(pk=pk).first()
    if task is None:
        raise Http404
    details = _safe_value(list(task.details or [])[:100])
    return {
        **_task_payload(task),
        'details': details,
        'log_available': (
            _data_dir() / 'tasks' / f'{task.pk}.log'
        ).is_file(),
    }


@debug_view
def task_log(request, pk):
    task = Task.objects.filter(pk=pk).only('pk').first()
    if task is None:
        raise Http404
    tasks_dir = (_data_dir() / 'tasks').resolve()
    path = tasks_dir / f'{task.pk}.log'
    if path.is_symlink() or not path.is_file() or path.resolve().parent != tasks_dir:
        raise Http404
    maximum = _int_arg(request, 'bytes', 16384, 1024, 65536)
    size = path.stat().st_size
    with path.open('rb') as stream:
        if size > maximum:
            stream.seek(size - maximum)
        raw = stream.read(maximum)
    text = raw.decode('utf-8', 'replace')
    if size > maximum:
        text = '…\n' + text
    return {
        'task_id': task.pk,
        'truncated': size > maximum,
        'bytes_returned': len(raw),
        'text': redact(text, 70000),
    }


@debug_view
def failures(request):
    limit = _int_arg(request, 'limit', 50, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = CrawlFailure.objects.filter(resolved=False).select_related('channel')
    total = rows.count()
    page = rows.order_by('-last_failed', '-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [
            {
                'channel_id': row.channel_id,
                'channel_name': row.channel.name,
                'channel_source': row.channel.source,
                'program_date': row.program_date,
                'reason': redact(row.reason, 700),
                'attempts': row.attempts,
                'auto_attempts': row.auto_attempts,
                'next_retry': row.next_retry,
                'last_failed': row.last_failed,
            }
            for row in page
        ],
    }


@debug_view
def config(request):
    opts = options()
    config_obj = None
    from .runtime_config import get_config
    config_obj = get_config()
    from .scheduling import summaries
    safe_options = {
        key: _safe_value(opts.get(key))
        for key in SAFE_CONFIG_KEYS
    }
    return {
        'options': safe_options,
        'runtime': {
            'auto_crawl': config_obj.auto_crawl,
            'epg_schedule_mode': config_obj.epg_schedule_mode,
            'interval_seconds': config_obj.interval_seconds,
            'auto_catalog': config_obj.auto_catalog,
            'catalog_schedule_mode': config_obj.catalog_schedule_mode,
            'catalog_interval_seconds': config_obj.catalog_interval_seconds,
            'auto_xmltv': config_obj.auto_xmltv,
            'xmltv_schedule_mode': config_obj.xmltv_schedule_mode,
            'xmltv_interval_seconds': config_obj.xmltv_interval_seconds,
            'task_timeout_seconds': config_obj.task_timeout_seconds,
            'source_timeout_seconds': config_obj.source_timeout_seconds,
            'last_daily_full_refresh': config_obj.last_daily_full_refresh,
        },
        'schedules': [
            {
                'label': row.get('label'),
                'enabled': row.get('enabled'),
                'pending': row.get('pending'),
                'next_run': row.get('next_run'),
                'waiting': row.get('waiting'),
            }
            for row in summaries(config_obj)
        ],
    }
