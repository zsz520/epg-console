"""Shared access controls for public EPG endpoints, across worker processes."""
import hashlib
import ipaddress
import secrets
import time
from datetime import timedelta
from django.core import signing
from django.db import DatabaseError
from django.db.models import F
from django.http import JsonResponse, HttpResponseRedirect
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from .models import ApiAccessKey, ApiRateBucket
from .options import options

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
    row = ApiAccessKey.objects.filter(digest=digest, enabled=True, **{
        'allow_diyp' if scope == 'diyp' else 'allow_web': True}).first()
    if row:
        request._epg_issue_credential = bool(provided)
        ApiAccessKey.objects.filter(pk=row.pk).filter(
            last_used_at__isnull=True).update(last_used_at=timezone.now())
        ApiAccessKey.objects.filter(pk=row.pk, last_used_at__lt=timezone.now()-timedelta(minutes=1)).update(last_used_at=timezone.now())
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

    def process_view(self, request, view_func, view_args, view_kwargs):
        from . import views, public_channels
        scope = ('diyp' if view_func == views.diyp else
                 'web' if view_func in (views.web_single_channel_epg, public_channels.detail) else None)
        if scope is None:
            return
        request._epg_api_scope = scope
        opts = options()
        if not opts['diyp_enabled' if scope == 'diyp' else 'web_api_enabled']:
            return reply({'error': ('DIYP' if scope == 'diyp' else 'Web API（网页节目详情）') + ' 接口已由管理员关闭。'}, status=403)
        try:
            if opts[f'{scope}_rate_limit_enabled']:
                allowed, retry = quota(scope, request.META.get('REMOTE_ADDR', ''), opts[f'{scope}_rate_limit_per_minute'])
                if not allowed:
                    response = reply({'error': '请求过于频繁，请稍后重试。', 'retry_after': retry}, status=429)
                    response['Retry-After'] = str(retry)
                    return response
            if opts[f'{scope}_key_required']:
                key = authorized_key(request, scope)
                if key is None:
                    if view_func == public_channels.detail:
                        from django.shortcuts import render
                        return render(request, 'public/access_required.html', {
                            'access_params':[(key,value) for key,value in request.GET.items() if key in ('date','group')],
                        }, status=401)
                    return reply({'error': '需要有效的接口密钥。请使用 X-API-Key、Authorization: Bearer 或 key 参数。'}, status=401)
                request._epg_access_key = key
                if request.GET.get('key') and view_func == public_channels.detail:
                    params = request.GET.copy()
                    params.pop('key', None)
                    return HttpResponseRedirect(request.path + ('?' + params.urlencode() if params else ''))
        except DatabaseError:
            return reply({'error': '访问控制暂不可用，请稍后重试。'}, status=503)
