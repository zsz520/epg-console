"""Shared access controls for public EPG endpoints, across worker processes."""
import hashlib
import ipaddress
import secrets
import time
from datetime import timedelta
from django.core import signing
from django.db import DatabaseError
from django.db.models import F, Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from .models import ApiAccessKey, ApiRateBucket
from .network import client_ip
from .options import request_options

COOKIE = 'epg_api_access'
SALT = 'epg.api-access.v1'
_last_prune = 0


def reply(data, status):
    return JsonResponse(data, status=status, json_dumps_params={'ensure_ascii':False})


def create_secret(instance):
    value = 'epg_' + secrets.token_urlsafe(32)
    instance.digest = hashlib.sha256(value.encode()).hexdigest()
    instance.fingerprint = value[:12] + '…'
    return value


def quota(scope, ip, limit):
    global _last_prune
    now = time.time()
    minute = int(now // 60)
    try:
        ip = str(ipaddress.ip_address(ip))
    except ValueError:
        ip = 'unknown'
    identity = hashlib.sha256(ip.encode()).hexdigest()
    row, _ = ApiRateBucket.objects.get_or_create(scope=scope, identity=identity, minute=minute)
    changed = ApiRateBucket.objects.filter(pk=row.pk, count__lt=limit).update(count=F('count') + 1)
    if now - _last_prune >= 60:
        ApiRateBucket.objects.filter(minute__lt=minute - 2).delete()
        _last_prune = now
    return bool(changed), 60 - int(now % 60)


def authorized_key(request, scope):
    header = request.headers.get('X-API-Key', '')
    auth = request.headers.get('Authorization', '')
    if not header and auth.lower().startswith('bearer '):
        header = auth[7:].strip()
    provided = header or request.GET.get('key', '')
    digest = None
    if provided:
        if len(provided) > 256:
            return None
        digest = hashlib.sha256(provided.encode()).hexdigest()
    else:
        try:
            digest = signing.loads(request.COOKIES.get(COOKIE, ''), salt=SALT, max_age=86400)
        except signing.BadSignature:
            pass
    if not isinstance(digest, str):
        return None
    row = ApiAccessKey.objects.filter(digest=digest, enabled=True, allow_diyp=True).first()
    if row:
        request._epg_issue_credential = bool(provided)
        now = timezone.now()
        ApiAccessKey.objects.filter(pk=row.pk).filter(
            Q(last_used_at__isnull=True) | Q(last_used_at__lt=now-timedelta(minutes=1))
        ).update(last_used_at=now)
    return row


class ApiAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(request, '_epg_api_scope', None):
            response['Cache-Control'] = 'private, no-store'
            response['Referrer-Policy'] = 'no-referrer'
            patch_vary_headers(response, ['Authorization', 'X-API-Key', 'Cookie'])
            if getattr(request, '_epg_access_key', None) and getattr(request, '_epg_issue_credential', False):
                response.set_cookie(COOKIE, signing.dumps(request._epg_access_key.digest, salt=SALT),
                                    max_age=86400, httponly=True, secure=request.is_secure(), samesite='Lax')
        return response

    def process_view(self, request, view_func, _view_args, _view_kwargs):
        from . import views
        if view_func != views.diyp:
            return
        scope = 'diyp'
        request._epg_api_scope = scope
        opts = request_options(request)
        if not opts['diyp_enabled']:
            return reply({'error': 'DIYP 已由管理员关闭。'}, status=403)
        try:
            if opts[f'{scope}_rate_limit_enabled']:
                allowed, retry = quota(scope, client_ip(request), opts[f'{scope}_rate_limit_per_minute'])
                if not allowed:
                    response = reply({'error': '请求过于频繁，请稍后重试。', 'retry_after': retry}, status=429)
                    response['Retry-After'] = str(retry)
                    return response
            if opts[f'{scope}_key_required']:
                key = authorized_key(request, scope)
                if key is None:
                    return reply({'error': '需要有效的接口密钥。请使用 X-API-Key、Authorization: Bearer 或 key 参数。'}, status=401)
                request._epg_access_key = key
        except DatabaseError:
            return reply({'error': '访问控制暂不可用，请稍后重试。'}, status=503)
