"""Opt-in management API for batch logo and XML export setting updates.

Write access is deliberately separate from the read-only diagnostic API.
Only an enabled key with ``allow_write`` can call these POST endpoints.
"""
import base64
import binascii
import hashlib
import json
import logging
from functools import wraps
from urllib.parse import urlsplit

from django.db import DatabaseError
from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import debug_api
from .change_history import bulk_change, capture
from .models import ApiAccessKey, Channel
from .options import request_options

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_BATCH_ITEMS = 100
MAX_BASE64_IMAGE_BYTES = 1024 * 1024
EDITABLE_SETTINGS = {
    'export_include_logos',
    'export_include_descriptions',
    'export_generator_info_url',
}


def _json(data, status=200):
    return JsonResponse(data, status=status, json_dumps_params={'ensure_ascii': False})


def _finish(response):
    return debug_api._finish(response)


def _authorize(request):
    token = request.headers.get('X-API-Key', '').strip()
    authorization = request.headers.get('Authorization', '').strip()
    if not token and authorization.lower().startswith('bearer '):
        token = authorization[7:].strip()
    if not token or len(token) > 256:
        return None, 401
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    key = ApiAccessKey.objects.filter(
        digest=digest, enabled=True, allow_write=True,
    ).first()
    if key is None:
        return None, 401
    now = timezone.now()
    ApiAccessKey.objects.filter(pk=key.pk).filter(
        last_used_at__isnull=True
    ).update(last_used_at=now)
    if key.last_used_at and (now - key.last_used_at).total_seconds() < 60:
        return key, None
    ApiAccessKey.objects.filter(pk=key.pk).update(last_used_at=now)
    return key, None


def management_view(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method != 'POST':
            return _finish(_json({'error': '只允许 POST 请求。'}, 405))
        opts = request_options(request)
        if not opts['debug_api_enabled']:
            return _finish(_json({'error': 'AI 调试与管理 API 已关闭。'}, 403))
        try:
            key, error = _authorize(request)
            if key is None:
                response = _json({'error': '需要允许管理写入 API 的有效密钥。'}, error)
                if error == 401:
                    response['WWW-Authenticate'] = 'Bearer'
                return _finish(response)
            allowed, retry = debug_api._quota(key, request, opts, scope='manage')
            if not allowed:
                response = _json({'error': '请求过于频繁，请稍后重试。', 'retry_after': retry}, 429)
                response['Retry-After'] = str(retry)
                return _finish(response)
            try:
                length = int(request.META.get('CONTENT_LENGTH') or 0)
                if length > MAX_BODY_BYTES:
                    return _finish(_json({'error': '请求体过大。'}, 413))
                try:
                    body = request.body
                except RequestDataTooBig:
                    return _finish(_json({'error': '请求体过大。'}, 413))
                if len(body) > MAX_BODY_BYTES:
                    return _finish(_json({'error': '请求体过大。'}, 413))
                payload = json.loads(body.decode('utf-8'))
                if not isinstance(payload, dict):
                    raise ValueError('请求体必须是 JSON 对象。')
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                return _finish(_json({'error': '请求体必须是有效的 JSON 对象。'}, 400))
            try:
                result = view(request, payload, *args, **kwargs)
            except ValueError as exc:
                return _finish(_json({'error': str(exc)[:200]}, 400))
            return _finish(_json(result) if not isinstance(result, JsonResponse) else result)
        except DatabaseError:
            return _finish(_json({'error': '管理 API 暂不可用。'}, 503))
        except Exception as exc:
            logger.warning('Management API failed: %s', type(exc).__name__)
            return _finish(_json({'error': '管理 API 内部错误。'}, 500))
    return wrapped


def _decode_image(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('logo_base64 不能为空。')
    value = value.strip()
    if value.lower().startswith('data:'):
        header, separator, data = value.partition(',')
        if not separator or ';base64' not in header.lower():
            raise ValueError('图片 data URL 必须使用 base64 编码。')
        value = data
    if len(value) > (MAX_BASE64_IMAGE_BYTES * 4 // 3) + 16:
        raise ValueError('单张台标超过 API 大小上限。')
    try:
        body = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError('logo_base64 不是有效的 base64。') from None
    if not body or len(body) > MAX_BASE64_IMAGE_BYTES:
        raise ValueError('单张台标超过 API 大小上限。')
    from .logos import image_data
    return image_data(body)


def _apply_logo(channel, item, base):
    from .logos import store, write_image
    url = item.get('logo_url')
    encoded = item.get('logo_base64')
    if bool(url) == bool(encoded):
        raise ValueError('每项必须且只能填写 logo_url 或 logo_base64。')
    if url:
        if not isinstance(url, str) or len(url) > 4096:
            raise ValueError('logo_url 无效。')
        stored, _downloaded = store(url, base, channel.name, channel.pk)
    else:
        clean, extension = _decode_image(encoded)
        stored = write_image(clean, extension, base, channel.name, channel.pk)
    if channel.logo == stored:
        return stored, False
    changed = bulk_change(
        [channel], ['logo'],
        lambda: Channel.objects.filter(pk=channel.pk).update(logo=stored),
    )
    return stored, bool(changed)


@csrf_exempt
@management_view
def batch_logos(request, payload):
    items = payload.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH_ITEMS:
        raise ValueError(f'items 必须包含 1–{MAX_BATCH_ITEMS} 个台标项。')
    from .logo_views import base_url
    base = base_url(request)
    results = []
    updated = unchanged = failed = 0
    with capture(None, f'管理 API 批量更新台标（{len(items)} 项）'):
        for entry in items:
            if not isinstance(entry, dict):
                failed += 1
                results.append({'status': 'failed', 'error': '台标项必须是对象。'})
                continue
            channel_id = entry.get('channel_id')
            if type(channel_id) is not int or channel_id < 1:
                failed += 1
                results.append({'channel_id': channel_id, 'status': 'failed',
                                'error': 'channel_id 必须是正整数。'})
                continue
            channel = Channel.objects.filter(pk=channel_id).first()
            if channel is None:
                failed += 1
                results.append({'channel_id': channel_id, 'status': 'failed',
                                'error': '频道不存在。'})
                continue
            try:
                stored, changed = _apply_logo(channel, entry, base)
                if changed:
                    updated += 1
                    status = 'updated'
                else:
                    unchanged += 1
                    status = 'unchanged'
                results.append({
                    'channel_id': channel.pk,
                    'name': channel.name,
                    'status': status,
                    'logo': stored,
                })
            except (ValueError, OSError) as exc:
                failed += 1
                message = str(exc) if isinstance(exc, ValueError) else '本地台标文件无法写入。'
                results.append({
                    'channel_id': channel.pk,
                    'name': channel.name,
                    'status': 'failed',
                    'error': debug_api.redact(message, 200),
                })
    logger.info('Management API logo batch: updated=%s unchanged=%s failed=%s',
                updated, unchanged, failed)
    return {
        'ok': failed == 0,
        'updated': updated,
        'unchanged': unchanged,
        'failed': failed,
        'results': results,
    }


@csrf_exempt
@management_view
def update_settings(request, payload):
    if not payload:
        raise ValueError('请求体不能为空。')
    unknown = [key for key in payload if key not in EDITABLE_SETTINGS]
    if unknown:
        raise ValueError('不支持修改这些设置：' + '、'.join(unknown[:10]))
    changes = {}
    for key, value in payload.items():
        if key in ('export_include_logos', 'export_include_descriptions'):
            if type(value) is not bool:
                raise ValueError(f'{key} 必须是 true 或 false。')
            changes[key] = value
        else:
            if not isinstance(value, str):
                raise ValueError(f'{key} 必须是网址字符串。')
            value = value.strip()
            if value:
                try:
                    target = urlsplit(value)
                    if (target.scheme not in ('http', 'https') or not target.hostname
                            or target.username or target.password or target.fragment
                            or len(value) > 500):
                        raise ValueError
                except ValueError:
                    raise ValueError(f'{key} 必须是无账号密码的 HTTP/HTTPS 地址。') from None
            changes[key] = value
    from .options import options
    from .runtime_config import get_config
    config = get_config()
    current = options(config)
    changed = [key for key, value in changes.items() if current.get(key) != value]
    if changed:
        with capture(None, '管理 API 修改 XML 导出设置'):
            config.options = {**(config.options or {}), **{key: changes[key] for key in changed}}
            config.save()
        from .tasks import enqueue
        enqueue('xml', params={'settings_update': timezone.now().isoformat()})
    logger.info('Management API settings update: %s', ','.join(changed) or 'no-change')
    return {
        'ok': True,
        'changed': changed,
        'settings': {key: options(config).get(key) for key in changes},
    }
