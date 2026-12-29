"""Bounded HTTP access records and conservative source diagnostics."""
import datetime
import logging
import re
import time

from django.core.exceptions import AppRegistryNotReady, ImproperlyConfigured
from django.db import DatabaseError, transaction
from django.db.models import F, Q
from django.utils import timezone
from .db_retry import write_transaction
from .network import client_ip

logger = logging.getLogger(__name__)
CATEGORIES = {
    'program':'程序异常', 'upstream':'上游响应', 'network':'网络／超时',
    'config':'配置／认证', 'data':'数据／协议异常', 'unknown':'待排查',
}
_last_prune = 0


def clean_reason(value):
    from crawl.source_env import redact
    text = redact(str(value or ''))
    text = re.sub(r'(?i)\bBearer\s+[^\s,;]+', 'Bearer ***', text)
    text = re.sub(r'(?i)((?:token|password|secret|authorization|cookie)\s*[=:]\s*)[^\s,;]+', r'\1***', text)
    text = re.sub(r'(?:https?|socks5h?)://[^\s)]+', '[接口地址]', text)
    return ''.join(c for c in text if c >= ' ' or c == '\n')[:700]


def classify(message, error=None):
    if isinstance(error, (ImportError, SyntaxError, NameError, TypeError, AttributeError)):
        return 'program'
    text = clean_reason(message).lower()
    if any(term in text for term in ('no module named','nameerror','typeerror','attributeerror','is not iterable','has no attribute')):
        return 'program'
    # Empty requested days and future-date gaps are upstream availability, not
    # missing configuration or a parser failure.
    availability = (
        '没有请求日期', '没有该日期', '没有对应日期', '没有该日',
        '没有返回节目', '没有有效节目', '没有节目', '没有节目单',
        '暂无节目', '暂无该日期', '未提供请求日期', '未提供当天',
        '未提供该日期', '未提供该日节目', '接口请求成功，但未提供',
        '接口请求成功，但该频道在请求日期暂无节目',
    )
    if (any(term in text for term in availability)
            or re.search(r'(?:没有|未提供).{0,60}(?:日期|当天|的节目|有效节目|节目单)', text)):
        return 'upstream'
    if any(term in text for term in ('未注册','未配置','配置错误','缺少依赖','未提供','token','授权','认证','401','403')):
        # An empty requested day is data availability, not missing configuration.
        if '未提供请求日期' not in text and '未提供当天' not in text:
            return 'config'
    if isinstance(error, (TimeoutError,ConnectionError)) or any(term in text for term in ('timeout','timed out','超时','ssl','tls','连接','网络','dns','network','connection','断流')):
        return 'network'
    if any(term in text for term in ('字段','格式','解析','json','冲突','开始时间','结束时间','所属频道','数据结构')):
        return 'data'
    if any(term in text for term in ('http','暂无','空目录','未返回','未获取','无节目','502','503','404','429','网站','接口不可用')):
        return 'upstream'
    return 'unknown'


def observe(source_id, kind, success, message='', *, elapsed=0, context='', error=None, category=None):
    """Diagnostics must never turn a successful source request into a failure."""
    try:
        from .models import SourceHealth
        now = timezone.now()
        values = {'checked_at':now, 'success':bool(success),
                  'duration_ms':max(0, int(elapsed * 1000))}
        if success:
            values.update(last_success_at=now, success_count=F('success_count') + 1,
                          consecutive_failures=0,
                          success_message=clean_reason(message or '请求成功。'),
                          success_context=clean_reason(context)[:180])
        else:
            reason = clean_reason(message or '来源未返回有效结果。')
            values.update(last_failure_at=now, failure_count=F('failure_count') + 1,
                          consecutive_failures=F('consecutive_failures')+1,
                          category=category if isinstance(category,str) and category in CATEGORIES else classify(message, error), reason=reason,
                          context=clean_reason(context)[:180])
        with write_transaction():
            row, _ = SourceHealth.objects.get_or_create(source_id=str(source_id)[:64], kind=kind)
            SourceHealth.objects.filter(pk=row.pk).update(**values)
    except (DatabaseError, AppRegistryNotReady, ImproperlyConfigured):
        logger.debug('来源健康记录暂不可用。')


def prune_access_logs(opts):
    from .models import PublicAccessStat, WebAccessLog
    cutoff = timezone.now() - datetime.timedelta(days=opts['access_log_retention_days'])
    limit = opts['access_log_max_rows']
    boundary = list(WebAccessLog.objects.order_by('-pk').values_list('pk', flat=True)[limit:limit+1])
    query = Q(created_at__lt=cutoff)
    if boundary:
        query |= Q(pk__lte=boundary[0])
    WebAccessLog.objects.filter(query).delete()
    PublicAccessStat.objects.filter(
        day__lt=timezone.localtime(cutoff).date()
    ).delete()


class WebAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        started = time.monotonic()
        response = self.get_response(request)
        path = request.path
        from .path_config import active_prefixes
        admin_base = f"/{active_prefixes()['admin_prefix']}/"
        if path.startswith(('/static/', '/logo/', admin_base + 'access-logs/', admin_base + 'csrf-token/')) or path in ('/healthz/', '/favicon.ico'):
            return response
        try:
            from .options import request_options
            from .access_log_buffer import enqueue as enqueue_access_log
            opts = request_options(request)
            if not opts['access_log_enabled']:
                return response
            address = client_ip(request) or None
            user = getattr(request, 'user', None)
            public_access = getattr(request, '_epg_public_access', None)
            entry = {
                'created_at': timezone.now().isoformat(),
                'method': request.method[:12],
                'path': path[:500],
                'status': response.status_code,
                'duration_ms': max(0, int((time.monotonic() - started) * 1000)),
                'ip': address,
                'username': user.get_username()[:150] if user and user.is_authenticated else '',
                'user_agent': clean_reason(request.META.get('HTTP_USER_AGENT', ''))[:300],
            }
            if isinstance(public_access, dict):
                entry['public_access'] = {
                    'endpoint': public_access.get('endpoint'),
                    'channel_id': public_access.get('channel_id', 0),
                    'request_date': public_access.get('request_date'),
                    'hit': bool(public_access.get('hit')),
                }
            if not enqueue_access_log(entry, opts['access_log_max_rows']):
                from .models import WebAccessLog
                from .public_stats import record_entry
                log_entry = {
                    key: value for key, value in entry.items()
                    if key != 'public_access'
                }
                with transaction.atomic():
                    WebAccessLog.objects.create(**log_entry)
                    if 'public_access' in entry:
                        record_entry(entry)
            global _last_prune
            if time.monotonic() - _last_prune > 60:
                prune_access_logs(opts)
                _last_prune = time.monotonic()
        except DatabaseError:
            logger.debug('网页访问日志暂不可写入。')
        return response
