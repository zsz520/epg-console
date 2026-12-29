"""Read-only, scoped diagnostics for AI-assisted debugging.

The API never returns proxy values, environment values, tokens, webhook URLs,
raw task parameters or unredacted logs. It is deliberately read-only and
requires a dedicated ApiAccessKey with allow_debug enabled.
"""
import hashlib
import json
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
from django.db.models import Count, Max, Q, Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.cache import patch_vary_headers

from .models import (
    AlertEvent,
    AlertState,
    ApiAccessKey,
    CatalogChange,
    Channel,
    ChannelFailureDay,
    ChangeSet,
    CrawlFailure,
    Crawl_log,
    Epg,
    InspectionReport,
    LogoMapping,
    PublicAccessStat,
    SourceEnvironment,
    SourceHealth,
    Task,
    WebAccessLog,
    XmltvFeed,
)
from .options import options, request_options
from .network import client_ip

logger = logging.getLogger(__name__)
SERVICE_NAME = 'epg-console'
API_VERSION = 1
BUILD_INFO_FILE = 'build-info.json'
REVISION_PATTERN = re.compile(r'^[0-9a-fA-F]{7,64}$')
_PROCESS_STARTED_MONO = time.monotonic()
SENSITIVE_KEY = re.compile(
    r'(?i)(token|password|passwd|pwd|secret|authorization|cookie|'
    r'proxy|webhook|credential|api[_-]?key|access[_-]?token|email)'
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


def _bad_request(message):
    return _json({'error': message}, 400)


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
    from .rate_limit import consume
    limit = max(1, min(100000, int(opts['debug_rate_limit_per_minute'])))
    ip = client_ip(request) or 'unknown'
    return consume(scope, f'{key.pk}:{ip}', limit)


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
            request._epg_debug_key = key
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


def _normal_revision(value):
    value = str(value or '').strip()
    return value if REVISION_PATTERN.fullmatch(value) else None


def _read_build_info(base_dir):
    try:
        value = json.loads(
            (Path(base_dir) / BUILD_INFO_FILE).read_text(encoding='utf-8')
        )
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _git_revision(base_dir):
    """Read the checkout commit without invoking external commands."""
    dot_git = Path(base_dir) / '.git'
    try:
        head = (dot_git / 'HEAD').read_text(encoding='utf-8').strip()
        if not head.startswith('ref:'):
            return _normal_revision(head)
        ref = head[4:].strip()
        if not ref.startswith('refs/'):
            return None
        ref_path = (dot_git / ref).resolve()
        dot_git = dot_git.resolve()
        if dot_git not in ref_path.parents:
            return None
        if ref_path.is_file():
            return _normal_revision(ref_path.read_text(encoding='utf-8'))
        packed = dot_git / 'packed-refs'
        for line in packed.read_text(encoding='utf-8').splitlines():
            if line.startswith('#') or ' ' not in line:
                continue
            sha, name = line.split(' ', 1)
            if name.strip() == ref:
                return _normal_revision(sha)
    except OSError:
        pass
    return None


def _build_payload():
    base_dir = Path(settings.BASE_DIR)
    file_info = _read_build_info(base_dir)
    environment_revision = _normal_revision(
        os.getenv('EPG_BUILD_REVISION')
    )
    image_revision = _normal_revision(file_info.get('revision'))
    if environment_revision:
        revision, source = environment_revision, 'environment'
    elif image_revision:
        revision = image_revision
        source = 'code-update' if file_info.get('source') == 'code-update' else 'image'
    else:
        revision = _git_revision(base_dir)
        source = 'git' if revision else 'unknown'
    built_at = (
        os.getenv('EPG_BUILD_TIME')
        or file_info.get('built_at')
        or ''
    )
    built_at = str(built_at).strip()[:64] or None
    return {
        'version': _version(),
        'revision': revision,
        'short_revision': revision[:12] if revision else None,
        'built_at': built_at,
        'revision_source': source,
    }


def _server_payload():
    return {
        'time': timezone.now(),
        'timezone': timezone.get_current_timezone_name(),
        'process_uptime_seconds': max(
            0, int(time.monotonic() - _PROCESS_STARTED_MONO)
        ),
    }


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
    build = _build_payload()
    from epg.redis_config import runtime_summary
    return {
        'service': SERVICE_NAME,
        'api_version': API_VERSION,
        'version': build['version'],
        'build': {key: value for key, value in build.items() if key != 'version'},
        'python': platform.python_version(),
        'django': django.get_version(),
        'database': {'ok': True},
        'cache': runtime_summary(),
        'server': _server_payload(),
        'worker': {
            'heartbeat_age_seconds': age,
            'alive': age is not None and age < 30,
        },
        'counts': {
            'channels': Channel.objects.count(),
            'enabled_channels': Channel.objects.filter(ineed=1, has_epg=1).count(),
            'missing_logos': Channel.objects.filter(
                Q(logo__isnull=True) | Q(logo=''),
            ).count(),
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
def version(request):
    build = _build_payload()
    return {
        'service': SERVICE_NAME,
        'api_version': API_VERSION,
        **build,
        'runtime': {
            'python': platform.python_version(),
            'django': django.get_version(),
        },
        'server': _server_payload(),
    }


@debug_view
def updates(request):
    from .code_update import branch, cached_latest, current_info, repository
    return {
        'current': current_info(),
        'latest': cached_latest(),
        'repository': repository(),
        'branch': branch(),
    }


@debug_view
def index(request):
    build = _build_payload()
    key = getattr(request, '_epg_debug_key', None)
    opts = request_options(request)
    return {
        'service': SERVICE_NAME,
        'api_version': API_VERSION,
        'version': build['version'],
        'build': {name: value for name, value in build.items() if name != 'version'},
        'authentication': {
            'headers': ['X-API-Key', 'Authorization'],
            'bearer': True,
            'query_parameter': False,
            'snapshot_supported': False,
            'required_scope': 'allow_debug',
        },
        'rate_limit': {
            'per_minute': int(opts['debug_rate_limit_per_minute']),
            'scope': 'key_and_ip',
        },
        'write_access_for_current_key': bool(
            key is not None and getattr(key, 'allow_write', False)
        ),
        'debug_endpoints': [
            {
                'method': 'GET',
                'path': '/api/ai/',
                'description': '服务索引、认证要求、版本与可用接口',
            },
            {
                'method': 'GET',
                'path': '/api/ai/version/',
                'description': '程序版本、Git 提交号、构建时间与运行环境',
            },
            {
                'method': 'GET',
                'path': '/api/ai/updates/',
                'description': '当前代码版本与最近一次 GitHub 代码升级检查结果',
            },
            {
                'method': 'GET',
                'path': '/api/ai/status/',
                'description': '服务版本、数据库、worker 心跳与核心统计',
            },
            {
                'method': 'GET',
                'path': '/api/ai/sources/',
                'query': ['q', 'limit', 'offset'],
                'description': '来源清单、频道数、最近健康状态与环境摘要',
            },
            {
                'method': 'GET',
                'path': '/api/ai/sources/{source_id}/',
                'description': '单个来源的详细健康记录和最近任务',
            },
            {
                'method': 'GET',
                'path': '/api/ai/channels/',
                'query': ['q', 'source', 'enabled', 'limit', 'offset'],
                'description': '按名称、来源、启用状态查询频道及当天节目数',
            },
            {
                'method': 'GET',
                'path': '/api/ai/channels/{channel_id}/',
                'description': '单个频道配置、来源映射、节目覆盖和未解决失败',
            },
            {
                'method': 'GET',
                'path': '/api/ai/logo-mappings/',
                'query': ['q', 'limit', 'offset'],
                'description': '频道名到台标的映射与当前默认台标',
            },
            {
                'method': 'GET',
                'path': '/api/ai/channels/{channel_id}/programmes/',
                'query': ['date', 'limit', 'offset'],
                'description': '按后台相同规则查看单频道某日节目',
            },
            {
                'method': 'GET',
                'path': '/api/ai/xmltv/',
                'description': 'XMLTV 来源状态与自动更新计划',
            },
            {
                'method': 'GET',
                'path': '/api/ai/tasks/',
                'query': ['status', 'kind', 'source', 'q', 'limit', 'offset'],
                'description': '任务列表与状态筛选',
            },
            {
                'method': 'GET',
                'path': '/api/ai/tasks/{task_id}/',
                'description': '任务详情与脱敏后的 details',
            },
            {
                'method': 'GET',
                'path': '/api/ai/tasks/{task_id}/log/',
                'query': ['bytes'],
                'description': '任务日志尾部，内容已脱敏',
            },
            {
                'method': 'GET',
                'path': '/api/ai/failures/',
                'query': ['limit', 'offset'],
                'description': '未解决的抓取失败项',
            },
            {
                'method': 'GET',
                'path': '/api/ai/inspections/',
                'query': ['limit', 'offset'],
                'description': '频道体检报告列表与问题摘要',
            },
            {
                'method': 'GET',
                'path': '/api/ai/inspections/{report_id}/',
                'query': ['limit', 'offset'],
                'description': '单次频道体检报告和问题明细',
            },
            {
                'method': 'GET',
                'path': '/api/ai/changes/',
                'query': ['q', 'limit', 'offset'],
                'description': '频道与设置修改记录',
            },
            {
                'method': 'GET',
                'path': '/api/ai/changes/{change_id}/',
                'description': '单次修改记录及脱敏后的修改前后值',
            },
            {
                'method': 'GET',
                'path': '/api/ai/catalog-changes/',
                'query': ['source', 'kind', 'status', 'limit', 'offset'],
                'description': '来源目录新增、下架、改名与 ID 变化',
            },
            {
                'method': 'GET',
                'path': '/api/ai/notifications/',
                'query': ['status', 'phase', 'limit', 'offset'],
                'description': '异常通知状态与发送结果，不返回 Webhook 地址',
            },
            {
                'method': 'GET',
                'path': '/api/ai/logs/crawl/',
                'query': ['level', 'q', 'limit', 'offset'],
                'description': '脱敏后的抓取日志',
            },
            {
                'method': 'GET',
                'path': '/api/ai/logs/access/',
                'query': ['q', 'method', 'status', 'date', 'limit', 'offset'],
                'description': '脱敏访问日志，不返回原始 IP 和 User-Agent',
            },
            {
                'method': 'GET',
                'path': '/api/ai/logs/public/',
                'query': ['date', 'limit'],
                'description': '公开 DIYP 与台标接口的隐私聚合统计',
            },
            {
                'method': 'GET',
                'path': '/api/ai/config/',
                'description': '不包含密钥的设置摘要和调度状态',
            },
            {
                'method': 'GET',
                'path': '/api/ai/files/',
                'query': [
                    'path', 'q', 'recursive', 'extensions',
                    'older_than_days', 'sort', 'order', 'limit', 'offset',
                ],
                'description': '浏览 data 根目录和子目录，受保护项只返回元数据',
            },
        ],
        'management_endpoints': [
            {
                'method': 'POST',
                'path': '/api/ai/manage/channels/',
                'description': '创建、更新、删除、启停或重排频道，可提交节目单抓取任务',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/channel-aliases/',
                'description': '批量校验并更新全部频道的本频道正则',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/logos/',
                'description': '批量更新 1–100 个频道台标',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/logo-mappings/',
                'description': '新增、更新或删除频道名到台标的映射',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/default-logo/',
                'description': '上传、转存或清空 DIYP 默认台标',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/logo-transfer/',
                'description': '提交频道、映射和默认台标的批量转存任务',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/logo-cleanup/',
                'description': '预览或清理未被引用的本地台标文件',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/xmltv/',
                'description': '新增、更新、删除或刷新 XMLTV 来源',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/tasks/',
                'description': '创建、预览、取消或重试后台任务',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/source-environments/',
                'description': '保存、测试来源代理与环境变量，或提交来源抓取任务',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/inspections/',
                'description': '运行频道体检或重抓报告中的异常频道',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/maintenance/',
                'description': '提交备份、失败补抓或清理任务',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/files/',
                'description': '浏览、读写、新建、重命名、上传、删除或按条件清理文件',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/catalog-changes/',
                'description': '预览、应用或忽略目录变更',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/changes/{change_id}/undo/',
                'description': '撤销一条可逆的修改记录',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/notifications/test/',
                'description': '提交一条测试通知',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/settings/',
                'description': '按后台同样规则修改设置中心选项（密钥只写不回显）',
                'requires_scope': 'allow_write',
            },
            {
                'method': 'POST',
                'path': '/api/ai/manage/code-update/',
                'description': '检查 GitHub 更新或确认升级程序代码并重启容器',
                'requires_scope': 'allow_write',
            },
        ],
        'server': _server_payload(),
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
                'logo_configured': bool(row.logo),
                'logo': _display_logo(row.logo),
                'patten': row.patten or '',
                'today_programmes': counts.get(str(row.pk), 0),
                'latest_programme_date': row.last_program_date,
                'last_crawl_at': row.last_crawl_dt,
            }
            for row in page
        ],
    }


def _channel_payload(row):
    return {
        'id': row.pk,
        'name': row.name,
        'tvg_name': row.tvg_name,
        'tvg_id': row.tvg_id,
        'categories': row.category_names,
        'source': row.source,
        'enabled': bool(row.ineed),
        'has_epg': bool(row.has_epg),
        'logo_configured': bool(row.logo),
        'logo': _display_logo(row.logo),
        'patten': row.patten or '',
        'recrawl': bool(row.recrawl),
        'last_program_date': row.last_program_date,
        'last_crawl_at': row.last_crawl_dt,
    }


def _display_logo(value):
    from .logos import display_url
    return display_url(value)


@debug_view
def logo_mappings(request):
    from .catalog import name_key
    query = (request.GET.get('q') or '').strip().lower()
    limit = _int_arg(request, 'limit', 100, 1, 200)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = LogoMapping.objects.all()
    if query:
        rows = rows.filter(
            Q(channel_name__icontains=query) | Q(logo_url__icontains=query)
        )
    total = rows.count()
    page = rows.order_by('channel_name', 'pk')[offset:offset + limit]
    channel_names = {
        name_key(name): name
        for name in Channel.objects.values_list('name', flat=True)
    }
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'default_logo': _display_logo(options().get('diyp_default_logo', '')),
        'default_logo_enabled': bool(options().get('diyp_default_logo_enabled', False)),
        'results': [
            {
                'id': row.pk,
                'channel_name': row.channel_name,
                'logo_url': _display_logo(row.logo_url),
                'matches_channel': channel_names.get(
                    name_key(row.channel_name), ''
                ),
            }
            for row in page
        ],
    }


@debug_view
def files(request):
    from .file_manager import query_directory
    try:
        listing = query_directory(request.GET)
    except (ValueError, OSError) as exc:
        return _bad_request(str(exc)[:200])
    return {
        **listing,
        'actions': {
            'read': 'POST /api/ai/manage/files/ {"action":"read","path":"download/all.xml"}',
            'write': 'POST /api/ai/manage/files/ {"action":"write","path":"download/a.txt","content":"...","confirm":true}',
            'mkdir': 'POST /api/ai/manage/files/ {"action":"mkdir","path":"download","name":"new","confirm":true}',
            'rename': 'POST /api/ai/manage/files/ {"action":"rename","path":"download/a.txt","name":"b.txt","confirm":true}',
            'upload': 'POST /api/ai/manage/files/ {"action":"upload","path":"download","files":[{"name":"a.txt","content_base64":"..."}],"confirm":true}',
            'delete': 'POST /api/ai/manage/files/ {"action":"delete","paths":[...],"confirm":true}',
            'prune': 'POST /api/ai/manage/files/ {"action":"prune","path":"tasks","older_than_days":30,"confirm":true}',
            'dry_run': '传入 "dry_run": true 可先预览，不删除文件',
        },
    }


@debug_view
def channel_detail(request, pk):
    channel = Channel.objects.filter(pk=pk).first()
    if channel is None:
        raise Http404
    try:
        from .catalog import parse_mapping_entries
        mapping = [
            {
                'source': source,
                'identifier': redact(identifier, 500),
            }
            for source, identifier in parse_mapping_entries(channel.channel_id)
        ]
        mapping_valid = True
    except Exception:
        mapping = []
        mapping_valid = False
    dates = (
        Epg.objects.filter(channel_id=str(channel.pk))
        .values('program_date')
        .annotate(count=Count('pk'))
        .order_by('-program_date')
    )
    failures = (
        CrawlFailure.objects.filter(channel=channel, resolved=False)
        .order_by('-last_failed', '-pk')[:30]
    )
    failure_days = (
        ChannelFailureDay.objects.filter(channel=channel)
        .order_by('-day')[:30]
    )
    return {
        **_channel_payload(channel),
        'descr': redact(channel.descr, 1000),
        'remark': redact(channel.remark, 1000),
        'regex_configured': bool(channel.patten),
        'mapping': mapping,
        'mapping_valid': mapping_valid,
        'programme_dates': [
            {'date': row['program_date'], 'count': row['count']}
            for row in dates[:120]
        ],
        'unresolved_failures': [
            {
                'program_date': row.program_date,
                'reason': redact(row.reason, 700),
                'attempts': row.attempts,
                'auto_attempts': row.auto_attempts,
                'next_retry': row.next_retry,
                'last_failed': row.last_failed,
            }
            for row in failures
        ],
        'failure_days': [
            {
                'day': row.day,
                'consecutive_failures': row.consecutive_failures,
                'max_consecutive_failures': row.max_consecutive_failures,
                'attempts': row.attempts,
            }
            for row in failure_days
        ],
    }


@debug_view
def channel_programmes(request, pk):
    channel = Channel.objects.filter(pk=pk).first()
    if channel is None:
        raise Http404
    raw_day = (request.GET.get('date') or '').strip()
    if raw_day:
        try:
            day = datetime.date.fromisoformat(raw_day)
        except ValueError:
            return _bad_request('date 必须使用 YYYY-MM-DD 格式。')
    else:
        day = timezone.localdate()
    limit = _int_arg(request, 'limit', 200, 1, 500)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = Epg.get_single_epg(Epg, channel, day)
    total = len(rows)
    selected = rows[offset:offset + limit]
    return {
        'channel': _channel_payload(channel),
        'date': day,
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [
            {
                'title': redact(row.get('title'), 300),
                'description': redact(
                    row.get('descr') or row.get('desc') or '', 2000
                ),
                'starttime': row.get('starttime'),
                'endtime': row.get('endtime'),
                'source': row.get('source'),
                'gap_filler': bool(row.get('gap_filler')),
                'end_missing': bool(row.get('end_missing')),
                'end_next_day': bool(row.get('end_next_day')),
            }
            for row in selected
            if isinstance(row, dict)
        ],
    }


@debug_view
def xmltv(request):
    feeds = XmltvFeed.objects.order_by('priority', 'pk')
    from .runtime_config import get_config
    config = get_config()
    local_options = options(config)
    results = []
    for feed in feeds:
        from urllib.parse import urlsplit
        try:
            host = urlsplit(feed.url).hostname
        except ValueError:
            host = None
        results.append({
            'id': feed.pk,
            'name': feed.name,
            'priority': feed.priority,
            'url_host': host,
            'custom_user_agent': bool(feed.user_agent),
            'diyp_fallback_enabled': feed.diyp_fallback_enabled,
            'enabled': feed.enabled,
            'github_acceleration_enabled': feed.github_acceleration_enabled,
            'github_accelerator_count': len([
                line for line in (feed.github_accelerators or '').splitlines()
                if line.strip()
            ]),
            'schedule_mode': feed.schedule_mode,
            'schedule_times': feed.schedule_times,
            'schedule_interval_seconds': feed.schedule_interval_seconds,
            'schedule_next_run': feed.schedule_next_run,
            'channel_count': feed.channel_count,
            'programme_count': feed.programme_count,
            'last_updated': feed.last_updated,
            'last_error': redact(feed.last_error, 500),
        })
    return {
        'global_enabled': bool(config.auto_xmltv),
        'global_schedule_mode': config.xmltv_schedule_mode,
        'global_schedule_times': config.xmltv_schedule_times,
        'global_interval_seconds': config.xmltv_interval_seconds,
        'global_on_start': bool(config.xmltv_on_start),
        'retention_days': local_options['xmltv_retain_days'],
        'count': len(results),
        'results': results,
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


def _username(user):
    return user.get_username() if user is not None else None


def _inspection_payload(row, include_issues=False, limit=100, offset=0):
    issues = list(row.issues or [])
    fixed_count = sum(
        1 for item in issues
        if isinstance(item, dict) and item.get('fixed')
    )
    payload = {
        'id': row.pk,
        'created_at': row.created_at,
        'user': _username(row.user),
        'day': row.day,
        'channel_count': row.channel_count,
        'issue_count': len(issues),
        'active_count': len(issues) - fixed_count,
        'fixed_count': fixed_count,
        'summary': _safe_value(row.summary or {}),
    }
    if include_issues:
        payload.update({
            'limit': limit,
            'offset': offset,
            'results': _safe_value(issues[offset:offset + limit]),
        })
    return payload


@debug_view
def inspections(request):
    limit = _int_arg(request, 'limit', 30, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = InspectionReport.objects.select_related('user')
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [_inspection_payload(row) for row in page],
    }


@debug_view
def inspection_detail(request, pk):
    row = InspectionReport.objects.select_related('user').filter(pk=pk).first()
    if row is None:
        raise Http404
    limit = _int_arg(request, 'limit', 100, 1, 500)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    return _inspection_payload(
        row, include_issues=True, limit=limit, offset=offset,
    )


def _change_payload(row, include_entries=False):
    entries = list(row.entries or [])
    from .change_history import operator_label
    payload = {
        'id': row.pk,
        'created_at': row.created_at,
        'title': redact(row.title, 300),
        'user': _username(row.user),
        'actor': row.actor,
        'operator': operator_label(row),
        'undone_at': row.undone_at,
        'undone_by': _username(row.undone_by),
        'undone_actor': row.undone_actor,
        'entry_count': len(entries),
        'models': sorted({
            str(entry.get('model'))
            for entry in entries
            if isinstance(entry, dict)
        }),
    }
    if include_entries:
        payload['entries'] = _safe_value(entries[:100])
    return payload


@debug_view
def changes(request):
    limit = _int_arg(request, 'limit', 30, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = ChangeSet.objects.select_related('user', 'undone_by')
    query = (request.GET.get('q') or '').strip()
    if query:
        rows = rows.filter(
            Q(title__icontains=query)
            | Q(user__username__icontains=query)
            | Q(actor__icontains=query)
        )
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [_change_payload(row) for row in page],
    }


@debug_view
def change_detail(request, pk):
    row = (
        ChangeSet.objects.select_related('user', 'undone_by')
        .filter(pk=pk)
        .first()
    )
    if row is None:
        raise Http404
    return _change_payload(row, include_entries=True)


@debug_view
def catalog_changes(request):
    limit = _int_arg(request, 'limit', 50, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = CatalogChange.objects.select_related('handled_by')
    source = (request.GET.get('source') or '').strip()
    kind = (request.GET.get('kind') or '').strip()
    status = (request.GET.get('status') or '').strip()
    if source:
        rows = rows.filter(source=source)
    if kind:
        rows = rows.filter(kind=kind)
    if status:
        rows = rows.filter(status=status)
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [
            {
                'id': row.pk,
                'created_at': row.created_at,
                'source': row.source,
                'kind': row.kind,
                'kind_label': row.get_kind_display(),
                'old_id': redact(row.old_id, 500),
                'new_id': redact(row.new_id, 500),
                'old_name': redact(row.old_name, 300),
                'new_name': redact(row.new_name, 300),
                'status': row.status,
                'status_label': row.get_status_display(),
                'handled_at': row.handled_at,
                'handled_by': _username(row.handled_by),
            }
            for row in page
        ],
    }


@debug_view
def notifications(request):
    limit = _int_arg(request, 'limit', 50, 1, 100)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = AlertEvent.objects.select_related('state')
    status = (request.GET.get('status') or '').strip()
    phase = (request.GET.get('phase') or '').strip()
    if status:
        rows = rows.filter(status=status)
    if phase:
        rows = rows.filter(phase=phase)
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    from .options import options
    opts = options()
    states = AlertState.objects.order_by('-updated_at')
    return {
        'enabled': bool(opts['notification_enabled']),
        'webhook_configured': bool(opts['notification_webhook_url']),
        'count': total,
        'limit': limit,
        'offset': offset,
        'active_states': [
            {
                'key': row.key,
                'message': redact(row.message, 700),
                'cycle': row.cycle,
                'last_event_at': row.last_event_at,
                'updated_at': row.updated_at,
            }
            for row in states.filter(active=True)[:100]
        ],
        'results': [
            {
                'id': row.pk,
                'state_key': row.state.key,
                'phase': row.phase,
                'message': redact(row.message, 700),
                'status': row.status,
                'attempts': row.attempts,
                'created_at': row.created_at,
                'next_attempt': row.next_attempt,
                'delivered_at': row.delivered_at,
                'error': redact(row.error, 300),
            }
            for row in page
        ],
    }


@debug_view
def crawl_logs(request):
    limit = _int_arg(request, 'limit', 100, 1, 200)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = Crawl_log.objects.all()
    level = (request.GET.get('level') or '').strip()
    query = (request.GET.get('q') or '').strip()
    if level in ('1', '2'):
        rows = rows.filter(level=int(level))
    if query:
        rows = rows.filter(msg__icontains=query)
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [
            {
                'id': row.pk,
                'time': row.dt,
                'level': row.level,
                'level_label': row.get_level_display(),
                'message': redact(row.msg, 1000),
            }
            for row in page
        ],
    }


@debug_view
def access_logs(request):
    from .access_log_buffer import flush_now
    flush_now()
    limit = _int_arg(request, 'limit', 100, 1, 200)
    offset = _int_arg(request, 'offset', 0, 0, 10000)
    rows = WebAccessLog.objects.all()
    query = (request.GET.get('q') or '').strip()
    method = (request.GET.get('method') or '').strip().upper()
    status = (request.GET.get('status') or '').strip()
    raw_day = (request.GET.get('date') or '').strip()
    if query:
        rows = rows.filter(
            Q(path__icontains=query) | Q(username__icontains=query)
        )
    if method:
        rows = rows.filter(method=method)
    if status in ('2', '3', '4', '5'):
        start = int(status) * 100
        rows = rows.filter(status__gte=start, status__lt=start + 100)
    if raw_day:
        try:
            day = datetime.date.fromisoformat(raw_day)
        except ValueError:
            return _bad_request('date 必须使用 YYYY-MM-DD 格式。')
        rows = rows.filter(created_at__date=day)
    total = rows.count()
    page = rows.order_by('-pk')[offset:offset + limit]
    return {
        'count': total,
        'limit': limit,
        'offset': offset,
        'results': [
            {
                'id': row.pk,
                'time': row.created_at,
                'method': row.method,
                'path': redact(row.path, 500),
                'status': row.status,
                'duration_ms': row.duration_ms,
                'username': redact(row.username, 150),
                'source_ip_present': bool(row.ip),
            }
            for row in page
        ],
    }


@debug_view
def public_access_stats(request):
    from .access_log_buffer import flush_now
    from .public_stats import OTHER_DATE
    flush_now()
    raw_day = (request.GET.get('date') or '').strip()
    if raw_day:
        try:
            day = datetime.date.fromisoformat(raw_day)
        except ValueError:
            return _bad_request('date 必须使用 YYYY-MM-DD 格式。')
    else:
        day = timezone.localdate()
    limit = _int_arg(request, 'limit', 20, 1, 100)
    rows = PublicAccessStat.objects.filter(day=day)

    def metric(values):
        requests = int(values.get('requests') or 0)
        hits = int(values.get('hits') or 0)
        duration = int(values.get('duration_total') or 0)
        return {
            'requests': requests,
            'hits': hits,
            'misses': max(0, requests - hits),
            'hit_rate': round(hits * 100 / requests, 2) if requests else 0,
            'duration_total_ms': duration,
            'average_ms': round(duration / requests, 2) if requests else 0,
            'max_duration_ms': int(values.get('max_duration') or 0),
            'errors': int(values.get('errors') or 0),
            'server_errors': int(values.get('server_errors') or 0),
        }

    endpoint_values = list(
        rows.values('endpoint').annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
            duration_total=Sum('duration_total_ms'),
            max_duration=Max('duration_max_ms'),
            errors=Sum('request_count', filter=Q(status__gte=400)),
            server_errors=Sum('request_count', filter=Q(status__gte=500)),
        )
    )
    endpoints = {item['endpoint']: metric(item) for item in endpoint_values}
    total_values = {
        key: sum(item.get(key) or 0 for item in endpoint_values)
        for key in (
            'requests', 'hits', 'duration_total', 'max_duration',
            'errors', 'server_errors',
        )
    }
    groups = list(
        rows.values('endpoint', 'channel_id', 'request_date')
        .annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
            duration_total=Sum('duration_total_ms'),
            max_duration=Max('duration_max_ms'),
            errors=Sum('request_count', filter=Q(status__gte=400)),
            server_errors=Sum('request_count', filter=Q(status__gte=500)),
        )
        .order_by('-requests', 'endpoint', 'channel_id', 'request_date')[:limit]
    )
    channel_ids = {
        item['channel_id'] for item in groups if item['channel_id']
    }
    names = dict(
        Channel.objects.filter(pk__in=channel_ids).values_list('pk', 'name')
    )
    statuses = list(
        rows.values('endpoint', 'status')
        .annotate(
            requests=Sum('request_count'),
            duration_total=Sum('duration_total_ms'),
        )
        .order_by('endpoint', 'status')
    )
    return {
        'date': day,
        'privacy': {
            'stores_query_text': False,
            'stores_channel_name': False,
            'fields': [
                'day', 'endpoint', 'channel_id', 'request_date',
                'hit', 'status', 'request_count', 'duration',
            ],
        },
        'totals': metric(total_values),
        'endpoints': {
            'diyp': endpoints.get('diyp', metric({})),
            'icon': endpoints.get('icon', metric({})),
        },
        'statuses': [
            {
                'endpoint': item['endpoint'],
                'status': item['status'],
                'requests': int(item['requests'] or 0),
                'duration_total_ms': int(item['duration_total'] or 0),
            }
            for item in statuses
        ],
        'channels': [
            {
                'endpoint': item['endpoint'],
                'channel_id': item['channel_id'],
                'channel_name': names.get(item['channel_id'], ''),
                'request_date': (
                    None if item['request_date'] == OTHER_DATE
                    else item['request_date']
                ),
                'request_date_label': (
                    '其他日期' if item['request_date'] == OTHER_DATE
                    else item['request_date'].isoformat()
                ),
                **metric(item),
            }
            for item in groups
        ],
    }


@debug_view
def config(request):
    from .runtime_config import get_config
    config_obj = get_config()
    opts = options(config_obj)
    from .scheduling import summaries
    safe_options = {
        key: (
            _display_logo(opts.get(key))
            if key == 'diyp_default_logo'
            else _safe_value(opts.get(key))
        )
        for key in sorted(opts)
        if not SENSITIVE_KEY.search(key)
    }
    return {
        'options': safe_options,
        'runtime': {
            'auto_crawl': config_obj.auto_crawl,
            'crawl_on_start': config_obj.crawl_on_start,
            'epg_schedule_mode': config_obj.epg_schedule_mode,
            'epg_schedule_times': config_obj.epg_schedule_times,
            'interval_seconds': config_obj.interval_seconds,
            'auto_catalog': config_obj.auto_catalog,
            'catalog_on_start': config_obj.catalog_on_start,
            'catalog_schedule_mode': config_obj.catalog_schedule_mode,
            'catalog_schedule_times': config_obj.catalog_schedule_times,
            'catalog_interval_seconds': config_obj.catalog_interval_seconds,
            'auto_xmltv': config_obj.auto_xmltv,
            'xmltv_on_start': config_obj.xmltv_on_start,
            'xmltv_schedule_mode': config_obj.xmltv_schedule_mode,
            'xmltv_schedule_times': config_obj.xmltv_schedule_times,
            'xmltv_interval_seconds': config_obj.xmltv_interval_seconds,
            'task_timeout_seconds': config_obj.task_timeout_seconds,
            'source_timeout_seconds': config_obj.source_timeout_seconds,
            'split_midnight': config_obj.split_midnight,
            'fill_programme_gaps': config_obj.fill_programme_gaps,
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
