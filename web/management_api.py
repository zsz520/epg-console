"""Opt-in management API for AI-assisted operation of the console.

Write access is deliberately separate from the read-only diagnostic API.
Only an enabled key with ``allow_write`` can call these POST endpoints.
"""
import base64
import binascii
import hashlib
import json
import logging
from functools import wraps

from django import forms
from django.db import DatabaseError, transaction
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.http import Http404, JsonResponse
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


def _json(data, status=200):
    return JsonResponse(data, status=status, json_dumps_params={'ensure_ascii': False})


def _finish(response):
    return debug_api._finish(response)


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
            request._epg_management_key = key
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
            except Http404:
                return _finish(_json({'error': '资源不存在。'}, 404))
            except ValidationError as exc:
                message = '；'.join(exc.messages)
                return _finish(_json({'error': message[:500]}, 400))
            except ValueError as exc:
                return _finish(_json({'error': str(exc)[:200]}, 400))
            return _finish(_json(result) if not isinstance(result, JsonResponse) else result)
        except DatabaseError:
            return _finish(_json({'error': '管理 API 暂不可用。'}, 503))
        except Exception as exc:
            logger.warning('Management API failed: %s', type(exc).__name__)
            return _finish(_json({'error': '管理 API 内部错误。'}, 500))
    return wrapped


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


def _actor(request):
    key = getattr(request, '_epg_management_key', None)
    name = (getattr(key, 'name', '') or '').strip()
    return f'AI 管理 API · {name}'[:120] if name else 'AI 管理 API'


def _task_result(task, created=True):
    return {
        'ok': True,
        'created': created,
        'task': debug_api._task_payload(task),
    }


def _require_int(value, name, *, minimum=1, maximum=None):
    if type(value) is not int or value < minimum or (
        maximum is not None and value > maximum
    ):
        limit = f'，最大 {maximum}' if maximum is not None else ''
        raise ValueError(f'{name} 必须是 {minimum} 以上的整数{limit}。')
    return value


def _require_list(value, name, *, minimum=1, maximum=500, item_type=str):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f'{name} 必须是 {minimum}–{maximum} 项的数组。')
    valid_item = (
        (lambda item: type(item) is int)
        if item_type is int
        else (lambda item: isinstance(item, item_type))
    )
    if any(not valid_item(item) for item in value):
        raise ValueError(f'{name} 的每一项类型无效。')
    if item_type is dict:
        return list(value)
    return list(dict.fromkeys(value))


def _require_bool(value, name):
    if type(value) is not bool:
        raise ValueError(f'{name} 必须是 true 或 false。')
    return value


def _require_text(value, name, *, allow_empty=False, maximum=500):
    if not isinstance(value, str):
        raise ValueError(f'{name} 必须是字符串。')
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(f'{name} 不能为空。')
    if len(value) > maximum:
        raise ValueError(f'{name} 最多 {maximum} 字。')
    return value


def _require_confirm(payload, action):
    if payload.get('confirm') is not True:
        raise ValueError(f'{action}需要明确传入 "confirm": true。')


def _logo_view(value):
    """Keep local Chinese logo names visible and strip remote query secrets."""
    from .logos import display_url
    return display_url(value)


def _channel_payload(row):
    return {
        'id': row.pk,
        'name': row.name,
        'tvg_name': row.tvg_name,
        'tvg_id': row.tvg_id,
        'categories': row.category_names,
        'sort': row.sort,
        'sort_order': row.sort_order,
        'source': row.source,
        'mapping': row.channel_id,
        'enabled': bool(row.ineed),
        'has_epg': bool(row.has_epg),
        'recrawl': bool(row.recrawl),
        'logo': _logo_view(row.logo),
        'logo_configured': bool((row.logo or '').strip()),
        'patten': row.patten or '',
        'descr': row.descr or '',
        'remark': row.remark or '',
        'last_program_date': row.last_program_date,
    }


def _mapping_payload(row):
    matches = Channel.objects.filter(name__iexact=row.channel_name).first()
    return {
        'id': row.pk,
        'channel_name': row.channel_name,
        'logo_url': _logo_view(row.logo_url),
        'matches_channel_id': matches.pk if matches else None,
        'matches_channel': matches.name if matches else '',
    }


def _form_error(form):
    parts = []
    for field, errors in form.errors.items():
        label = field or '表单'
        parts.append(f'{label}：' + '；'.join(str(item) for item in errors))
    return '；'.join(parts) or '参数校验失败。'


def _channel_form_data(channel, payload, request):
    from .alias_management import validate_alias_pattern
    from .logo_management import validate_logo_url
    from .logos import write_image

    created = channel is None
    if created:
        name = _require_text(payload.get('name'), 'name', maximum=100)
        data = {
            'name': name,
            'tvg_name': name,
            'tvg_id': name,
            'sort': '未分组',
            'sort_order': '0',
            'logo': '',
            'source': '',
            'channel_id': '',
            'has_epg': '1',
            'ineed': '1',
            'recrawl': '0',
            'last_program_date': '',
            'descr': '',
            'remark': '',
            'patten': '',
        }
    else:
        data = {
            'name': channel.name,
            'tvg_name': channel.tvg_name,
            'tvg_id': channel.tvg_id or '',
            'sort': channel.sort,
            'sort_order': str(channel.sort_order),
            'logo': channel.logo or '',
            'source': channel.source or '',
            'channel_id': channel.channel_id or '',
            'has_epg': str(channel.has_epg),
            'ineed': str(channel.ineed),
            'recrawl': str(channel.recrawl),
            'last_program_date': (
                channel.last_program_date.isoformat()
                if channel.last_program_date else ''
            ),
            'descr': channel.descr or '',
            'remark': channel.remark or '',
            'patten': channel.patten or '',
        }

    if 'name' in payload:
        data['name'] = _require_text(payload['name'], 'name', maximum=100)
    if 'tvg_name' in payload:
        data['tvg_name'] = _require_text(payload['tvg_name'], 'tvg_name', maximum=100)
    if 'tvg_id' in payload:
        value = payload['tvg_id']
        data['tvg_id'] = '' if value is None else _require_text(
            value, 'tvg_id', allow_empty=True, maximum=100
        )
    if 'sort' in payload:
        value = payload['sort']
        if isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise ValueError('sort 必须是字符串或字符串数组。')
            value = '|'.join(item.strip() for item in value if item.strip())
        data['sort'] = _require_text(value, 'sort', maximum=500)
    if 'sort_order' in payload:
        data['sort_order'] = str(_require_int(payload['sort_order'], 'sort_order', minimum=0))
    if 'mapping' in payload or 'source_ids' in payload or 'source_mapping' in payload:
        key = 'mapping' if 'mapping' in payload else (
            'source_ids' if 'source_ids' in payload else 'source_mapping'
        )
        value = payload[key]
        if value is None:
            value = ''
        data['channel_id'] = _require_text(value, key, allow_empty=True, maximum=300)
    if 'source' in payload:
        value = payload['source']
        data['source'] = '' if value is None else _require_text(
            value, 'source', allow_empty=True, maximum=50
        )
    for api_key, field in (
        ('enabled', 'ineed'),
        ('ineed', 'ineed'),
        ('has_epg', 'has_epg'),
        ('epg_enabled', 'has_epg'),
        ('recrawl', 'recrawl'),
    ):
        if api_key in payload:
            value = _require_bool(payload[api_key], api_key)
            data[field] = '1' if value else '0'
    if 'last_program_date' in payload:
        value = payload['last_program_date']
        data['last_program_date'] = '' if value is None else _require_text(
            value, 'last_program_date', allow_empty=True, maximum=20
        )
    for key, maximum in (('descr', 500), ('remark', 500)):
        if key in payload:
            value = payload[key]
            data[key] = '' if value is None else _require_text(
                value, key, allow_empty=True, maximum=maximum
            )
    if 'patten' in payload:
        value = payload['patten']
        value = '' if value is None else str(value).strip()
        data['patten'] = validate_alias_pattern(value)

    if 'logo_base64' in payload:
        if 'logo' in payload:
            raise ValueError('logo 与 logo_base64 不能同时填写。')
        clean, extension = _decode_image(payload['logo_base64'])
        data['logo'] = write_image(
            clean,
            extension,
            _base_url(request),
            data['name'],
            channel.pk if channel else None,
        )
    elif 'logo' in payload:
        value = payload['logo']
        value = '' if value is None else _require_text(
            value, 'logo', allow_empty=True, maximum=400
        )
        if channel is None or value != (channel.logo or '').strip():
            data['logo'] = validate_logo_url(value, allow_empty=True)
        else:
            data['logo'] = value
    return data


def _base_url(request):
    from .logo_views import base_url
    return base_url(request)


def _apply_channel(request, payload):
    from .forms import ChannelForm
    from .models import Channel
    from .quick_edit import revision

    action = payload.get('action', 'update')
    if action in ('enable', 'disable', 'delete', 'reorder'):
        return _apply_channel_action(request, payload, action)
    if action == 'create':
        channel = None
        title = '管理 API 新增频道'
    else:
        raw_id = payload.get('id', payload.get('channel_id'))
        channel_id = _require_int(raw_id, 'id')
        channel = Channel.objects.filter(pk=channel_id).first()
        if channel is None:
            raise Http404
        title = f'管理 API 更新频道：{channel.name}'

    if action not in ('create', 'update'):
        raise ValueError('action 必须是 create、update、enable、disable、delete 或 reorder。')

    data = _channel_form_data(channel, payload, request)
    form = ChannelForm(data, instance=channel or Channel())
    if not form.is_valid():
        raise ValueError(_form_error(form))
    created = channel is None
    with capture(None, title, actor=_actor(request)):
        obj = form.save(commit=False)
        if created and obj.sort_order is None:
            obj.sort_order = 0
        obj.save()

    exported = {
        'name', 'tvg_id', 'tvg_name', 'sort', 'logo', 'has_epg',
        'ineed', 'source', 'channel_id',
    }
    if created or exported.intersection(form.changed_data):
        from .tasks import enqueue
        enqueue('xml', params={'channel_id': obj.pk, 'revision': revision(obj)})
    return {'ok': True, 'created': created, 'channel': _channel_payload(obj)}


def _apply_channel_action(request, payload, action):
    from .models import Channel
    from .tasks import enqueue
    from django.db import transaction

    if action == 'reorder':
        ids = _require_list(payload.get('ids'), 'ids', maximum=2000, item_type=int)
        if len(ids) != Channel.objects.count():
            raise ValueError('ids 必须包含当前全部频道，且顺序唯一。')
        rows = list(Channel.objects.filter(pk__in=ids))
        if len(rows) != len(ids):
            raise ValueError('ids 包含不存在的频道。')
        with capture(None, '管理 API 调整频道顺序', actor=_actor(request)):
            with transaction.atomic():
                from .change_history import bulk_change
                lookup = {row.pk: row for row in rows}
                arranged = [lookup[pk] for pk in ids]
                for index, row in enumerate(arranged, 1):
                    row.sort_order = index * 10
                bulk_change(
                    arranged,
                    ['sort_order'],
                    lambda: Channel.objects.bulk_update(arranged, ['sort_order']),
                )
        enqueue('xml', params={'channel_order': True})
        return {'ok': True, 'order': ids}

    if action == 'delete':
        _require_confirm(payload, '删除频道')
        raw_id = payload.get('id', payload.get('channel_id'))
        channel_id = _require_int(raw_id, 'id')
        channel = Channel.objects.filter(pk=channel_id).first()
        if channel is None:
            raise Http404
        name = channel.name
        with capture(None, f'管理 API 删除频道：{name}', actor=_actor(request)):
            channel.delete()
        enqueue('xml', params={'deleted_channel': channel_id})
        return {'ok': True, 'deleted': channel_id, 'name': name}

    raw_ids = payload.get('ids')
    if raw_ids is None:
        raw_ids = [payload.get('id', payload.get('channel_id'))]
    ids = _require_list(raw_ids, 'ids', maximum=200, item_type=int)
    rows = list(Channel.objects.filter(pk__in=ids))
    if len(rows) != len(ids):
        raise ValueError('部分频道不存在。')
    if action == 'enable':
        from .models import ChannelEmptyDay, ChannelFailureDay
        with capture(None, '管理 API 启用频道', actor=_actor(request)):
            with transaction.atomic():
                from .change_history import bulk_change
                queryset = Channel.objects.filter(pk__in=ids)
                bulk_change(
                    queryset,
                    ['ineed', 'has_epg'],
                    lambda: queryset.update(ineed=1, has_epg=1),
                )
                ChannelEmptyDay.objects.filter(channel_id__in=ids).delete()
                ChannelFailureDay.objects.filter(channel_id__in=ids).delete()
    elif action == 'disable':
        with capture(None, '管理 API 停用频道', actor=_actor(request)):
            from .change_history import bulk_change
            queryset = Channel.objects.filter(pk__in=ids)
            bulk_change(queryset, ['ineed'], lambda: queryset.update(ineed=0))
    enqueue('xml', params={'channel_ids': ids})
    return {'ok': True, 'updated': ids}


@csrf_exempt
@management_view
def channels(request, payload):
    return _apply_channel(request, payload)


@csrf_exempt
@management_view
def channel_aliases(request, payload):
    from .alias_management import validate_alias_pattern
    from .models import Channel

    items = payload.get('items')
    if items is None and isinstance(payload.get('patterns'), dict):
        items = [
            {
                'channel_id': int(key) if isinstance(key, str) and key.isdecimal() else key,
                'pattern': value,
            }
            for key, value in payload['patterns'].items()
        ]
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        raise ValueError('items 必须包含 1–500 个频道正则项。')
    plans = []
    errors = {}
    seen = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            errors[f'items[{index}]'] = '必须是对象。'
            continue
        try:
            channel_id = _require_int(item.get('channel_id', item.get('id')), 'channel_id')
            if channel_id in seen:
                raise ValueError('同一频道不能重复提交。')
            seen.add(channel_id)
            channel = Channel.objects.filter(pk=channel_id).first()
            if channel is None:
                raise ValueError('频道不存在。')
            if 'pattern' not in item:
                raise ValueError('缺少 pattern；清空请传空字符串。')
            pattern = validate_alias_pattern(item.get('pattern', ''))
            plans.append((channel, pattern))
        except (ValueError, ValidationError) as exc:
            errors[f'items[{index}]'] = (
                '；'.join(exc.messages)
                if isinstance(exc, ValidationError)
                else str(exc)
            )
    if errors:
        raise ValueError('；'.join(f'{key}: {value}' for key, value in errors.items()))
    updated = unchanged = 0
    results = []
    with capture(None, f'管理 API 批量更新频道别名（{len(plans)} 项）', actor=_actor(request)):
        with transaction.atomic():
            for channel, pattern in plans:
                if (channel.patten or '').strip() == pattern:
                    unchanged += 1
                    status = 'unchanged'
                else:
                    channel.patten = pattern
                    channel.save(update_fields=['patten'])
                    updated += 1
                    status = 'updated'
                results.append({
                    'channel_id': channel.pk,
                    'name': channel.name,
                    'pattern': pattern,
                    'status': status,
                })
    return {
        'ok': True,
        'updated': updated,
        'unchanged': unchanged,
        'results': results,
    }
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
    with capture(
        None,
        f'管理 API 批量更新台标（{len(items)} 项）',
        actor=_actor(request),
    ):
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
    from .options import options
    from .runtime_config import get_config
    from .settings_form import SPECS, SettingsForm
    from django import forms

    if not payload:
        raise ValueError('请求体不能为空。')
    config = get_config()
    form = SettingsForm(instance=config)
    spec_kinds = {key: kind for key, _label, kind, _max, _group in SPECS}
    allowed = set(form.fields) | {'diyp_default_logo'}
    unknown = [key for key in payload if key not in allowed]
    if unknown:
        raise ValueError('不支持修改这些设置：' + '、'.join(unknown[:10]))
    previous = options(config)
    previous_model = {
        key: getattr(config, key, None)
        for key in form.fields
        if key not in spec_kinds
    }
    data = _settings_form_data(config, form, spec_kinds, options)
    data.update({
        '_settings_full': '1',
        '_settings_version': '8',
        '_gap_settings_version': '1',
        '_code_update_version': '1',
        '_tvmao_description_version': '1',
        '_diyp_fuzzy_version': '1',
        '_diyp_fallback_version': '1',
        '_xmltv_retention_version': '1',
        '_access_settings_version': '1',
        '_public_content_version': '1',
        '_public_source_version': '1',
        '_public_categories_version': '1',
        '_public_completion_version': '1',
        '_export_description_version': '1',
        '_export_generator_info_version': '1',
        '_auto_disable_failure_version': '1',
        '_notification_version': '1',
        '_git_push_version': '1',
    })
    extra_options = {}
    for key, value in payload.items():
        if key == 'diyp_default_logo':
            from .logo_management import validate_logo_url
            extra_options[key] = validate_logo_url(
                '' if value is None else value,
                allow_empty=True,
            )
            continue
        data[key] = _settings_value(key, value, form, spec_kinds, forms)
        if key == 'notification_webhook_url' and value in (None, ''):
            data['_clear_webhook'] = '1'
        if key == 'git_push_token' and value in (None, ''):
            data['_clear_git_token'] = '1'
    bound = SettingsForm(data, instance=config)
    if not bound.is_valid():
        raise ValueError(_form_error(bound))
    with capture(None, '管理 API 修改系统设置', actor=_actor(request)):
        saved = bound.save()
        if extra_options:
            saved.options = {**(saved.options or {}), **extra_options}
            saved.save(update_fields=['options'])
    saved.refresh_from_db()
    current = options(saved)
    path_keys = {'epg_prefix', 'web_prefix', 'admin_prefix'}
    if any(previous[key] != current[key] for key in path_keys):
        from .path_config import reload_urls
        reload_urls({key: current[key] for key in path_keys})
    changed = []
    for key in payload:
        if key in spec_kinds:
            if previous.get(key) != current.get(key):
                changed.append(key)
        elif key == 'diyp_default_logo':
            if (previous.get(key) or '') != (current.get(key) or ''):
                changed.append(key)
        else:
            if previous_model.get(key) != getattr(saved, key, None):
                changed.append(key)
    export_keys = {
        'all_filename', 'cc_filename', 'local_filename', 'overseas_filename',
        'cc_categories', 'local_categories', 'overseas_categories',
        'exclude_categories', 'include_channels', 'export_days',
        'title_suffix', 'description_suffix', 'traditional_to_simplified',
        'export_display_name', 'export_include_logos',
        'export_include_descriptions', 'export_generator_info_url',
        'export_include_placeholder', 'split_midnight', 'fill_programme_gaps',
        'gap_filler_title', 'fill_midnight_start', 'midnight_start_title',
    }
    unordered = {
        'cc_categories', 'local_categories', 'overseas_categories',
        'exclude_categories', 'include_channels',
    }
    def changed_export():
        for key in export_keys:
            before = (
                previous.get(key) if key in previous
                else previous_model.get(key)
            )
            after = (
                current.get(key) if key in current
                else getattr(saved, key, None)
            )
            if key in unordered:
                if set(before or []) != set(after or []):
                    return True
            elif before != after:
                return True
        return False
    if changed and changed_export():
        from .tasks import enqueue
        enqueue('xml', params={'settings_update': timezone.now().isoformat()})
    response_settings = {}
    sensitive = ('token', 'password', 'secret', 'webhook', 'proxy')
    for key in payload:
        if any(word in key.lower() for word in sensitive):
            value = current.get(key) if key in current else getattr(saved, key, '')
            response_settings[key] = '***' if value else ''
        elif key == 'diyp_default_logo':
            response_settings[key] = _logo_view(current.get(key) or '')
        elif key in current:
            response_settings[key] = current[key]
        else:
            response_settings[key] = getattr(saved, key, None)
    logger.info('Management API settings update: %s', ','.join(changed) or 'no-change')
    return {
        'ok': True,
        'changed': changed,
        'settings': response_settings,
    }


def _settings_form_data(config, form, spec_kinds, options_fn):
    opts = options_fn(config)
    data = {}
    for name, field in form.fields.items():
        if name in ('epg_interval_unit', 'catalog_interval_unit', 'xmltv_interval_unit'):
            data[name] = '1'
            continue
        if name in spec_kinds:
            kind = spec_kinds[name]
            value = opts.get(name)
            if kind == 'bool':
                data[name] = 'on' if value else ''
            elif kind == 'lines' or kind in ('columns', 'ordered_categories'):
                data[name] = '\n'.join(value or []) if isinstance(value, (list, tuple)) else (value or '')
            elif kind in ('categories', 'sources', 'git_files'):
                data[name] = (
                    [item.strip() for item in value.replace(',', '\n').splitlines() if item.strip()]
                    if isinstance(value, str)
                    else list(value or [])
                )
            elif kind == 'visible_categories':
                if value is None:
                    data[name] = [key for key, _ in field.choices]
                else:
                    data[name] = list(value)
            elif kind in ('secret', 'webhook'):
                data[name] = ''
            else:
                data[name] = value if value is not None else ''
        else:
            value = getattr(config, name, field.initial)
            if isinstance(field, forms.BooleanField):
                data[name] = 'on' if value else ''
            elif name.endswith('_interval_seconds') and value is not None:
                data[name] = str(value)
            else:
                data[name] = '' if value is None else value
    return data


def _settings_value(key, value, form, spec_kinds, forms_module):
    kind = spec_kinds.get(key)
    field = form.fields.get(key)
    if kind == 'bool' or isinstance(field, forms_module.BooleanField):
        if type(value) is not bool:
            raise ValueError(f'{key} 必须是 true 或 false。')
        return 'on' if value else ''
    if kind in ('lines', 'columns', 'ordered_categories'):
        if isinstance(value, (list, tuple)):
            if any(not isinstance(item, str) for item in value):
                raise ValueError(f'{key} 必须是字符串或字符串数组。')
            return '\n'.join(value)
        if not isinstance(value, str):
            raise ValueError(f'{key} 必须是字符串或字符串数组。')
        return value
    if kind in ('categories', 'sources', 'git_files', 'visible_categories'):
        if value is None and kind == 'visible_categories':
            return [choice for choice, _ in field.choices]
        if isinstance(value, str):
            values = [item.strip() for item in value.replace(',', '\n').splitlines() if item.strip()]
        elif isinstance(value, (list, tuple)):
            if any(not isinstance(item, str) for item in value):
                raise ValueError(f'{key} 必须是字符串数组。')
            values = list(value)
        else:
            raise ValueError(f'{key} 必须是字符串数组。')
        return values
    if kind in ('secret', 'webhook'):
        if value is None or value == '':
            return ''
        if not isinstance(value, str):
            raise ValueError(f'{key} 必须是字符串或 null。')
        return value
    if kind == 'int':
        if type(value) is not int:
            raise ValueError(f'{key} 必须是整数。')
        return value
    if isinstance(field, forms_module.IntegerField):
        if type(value) is not int:
            raise ValueError(f'{key} 必须是整数。')
        return value
    if kind == 'time':
        if not isinstance(value, str):
            raise ValueError(f'{key} 必须是 HH:MM 字符串。')
        return value.strip()
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ValueError(f'{key} 必须是字符串。')
    return value


@csrf_exempt
@management_view
def logo_mappings(request, payload):
    from .logo_management import LogoMappingForm
    from .models import LogoMapping

    action = payload.get('action', 'create')
    if action == 'delete':
        _require_confirm(payload, '删除台标映射')
        raw_id = payload.get('id', payload.get('mapping_id'))
        mapping_id = _require_int(raw_id, 'id')
        mapping = LogoMapping.objects.filter(pk=mapping_id).first()
        if mapping is None:
            raise Http404
        name = mapping.channel_name
        mapping.delete()
        return {'ok': True, 'deleted': mapping_id, 'channel_name': name}
    if action not in ('create', 'update'):
        raise ValueError('action 必须是 create、update 或 delete。')
    existing = None
    if action == 'update':
        raw_id = payload.get('id', payload.get('mapping_id'))
        mapping_id = _require_int(raw_id, 'id')
        existing = LogoMapping.objects.filter(pk=mapping_id).first()
        if existing is None:
            raise Http404
    channel_name = payload.get(
        'channel_name', existing.channel_name if existing else ''
    )
    channel_name = _require_text(channel_name, 'channel_name', maximum=100)
    if 'logo_base64' in payload:
        if 'logo_url' in payload:
            raise ValueError('logo_url 与 logo_base64 不能同时填写。')
        clean, extension = _decode_image(payload['logo_base64'])
        from .logos import write_image
        logo_url = write_image(
            clean,
            extension,
            _base_url(request),
            channel_name,
        )
    elif 'logo_url' in payload:
        logo_url = payload['logo_url']
        if logo_url is None:
            logo_url = ''
    else:
        logo_url = existing.logo_url if existing else ''
    form = LogoMappingForm({
        'channel_name': channel_name,
        'logo_url': logo_url,
    }, instance=existing)
    if not form.is_valid():
        raise ValueError(_form_error(form))
    with capture(
        None,
        f'管理 API {"新增" if existing is None else "更新"}台标映射：{channel_name}',
        actor=_actor(request),
    ):
        mapping = form.save()
    return {'ok': True, 'mapping': _mapping_payload(mapping)}


@csrf_exempt
@management_view
def default_logo(request, payload):
    from .logo_management import validate_logo_url
    from .logos import write_image
    from .runtime_config import get_config

    if payload.get('clear') is True and (
        'logo_url' in payload or 'logo_base64' in payload
    ):
        raise ValueError('clear 与 logo_url/logo_base64 不能同时填写。')
    if 'logo_base64' in payload and 'logo_url' in payload:
        raise ValueError('logo_url 与 logo_base64 不能同时填写。')
    if 'logo_base64' in payload:
        clean, extension = _decode_image(payload['logo_base64'])
        value = write_image(
            clean,
            extension,
            _base_url(request),
            '默认台标',
        )
    elif 'logo_url' in payload:
        value = payload['logo_url']
        if value is None:
            value = ''
        value = validate_logo_url(value, allow_empty=True)
    elif payload.get('clear') is True:
        value = ''
    else:
        raise ValueError('请填写 logo_url、logo_base64，或传 clear: true。')
    config = get_config()
    with capture(None, '管理 API 修改 DIYP 默认台标', actor=_actor(request)):
        config.options = {**(config.options or {}), 'diyp_default_logo': value}
        config.save(update_fields=['options'])
    return {
        'ok': True,
        'logo': _logo_view(value),
        'logo_configured': bool(value),
        'enabled': bool((config.options or {}).get('diyp_default_logo_enabled', False)),
    }


@csrf_exempt
@management_view
def logo_transfer(request, payload):
    return _queue_logo_transfer(request, payload)


@csrf_exempt
@management_view
def logo_cleanup(request, payload):
    from .logo_management import delete_files, inventory

    action = payload.get('action', 'preview')
    base = _base_url(request)
    rows = inventory(base)
    unused = [row for row in rows if not row['used']]
    if action == 'preview':
        return {
            'ok': True,
            'total': len(rows),
            'used': len(rows) - len(unused),
            'unused': len(unused),
            'unused_files': [row['name'] for row in unused[:200]],
        }
    if action != 'delete':
        raise ValueError('action 必须是 preview 或 delete。')
    _require_confirm(payload, '清理未使用台标')
    allowed = {
        row['name']: [row['size'], row['mtime']]
        for row in rows
    }
    removed, skipped = delete_files(
        allowed,
        [row['name'] for row in unused],
    )
    return {'ok': True, 'removed': removed, 'skipped': skipped}


def _xmltv_payload(row):
    return {
        'id': row.pk,
        'name': row.name,
        'priority': row.priority,
        'url': _logo_view(row.url),
        'user_agent': row.user_agent,
        'github_acceleration_enabled': row.github_acceleration_enabled,
        'github_accelerators': row.github_accelerators.splitlines(),
        'diyp_fallback_enabled': row.diyp_fallback_enabled,
        'enabled': row.enabled,
        'schedule_mode': row.schedule_mode,
        'schedule_times': row.schedule_times,
        'schedule_interval_seconds': row.schedule_interval_seconds,
        'last_updated': row.last_updated,
        'last_error': debug_api.redact(row.last_error, 300),
        'channel_count': row.channel_count,
        'programme_count': row.programme_count,
    }


def _xmltv_form_data(feed, payload):
    if feed is None:
        name = _require_text(payload.get('name'), 'name', maximum=80)
        url = _require_text(payload.get('url'), 'url', maximum=2000)
        data = {
            'name': name,
            'url': url,
            'priority': 100,
            'user_agent': '',
            'github_acceleration_enabled': '',
            'github_accelerators': '',
            'diyp_fallback_enabled': 'on',
            'enabled': 'on',
            'schedule_mode': 'inherit',
            'schedule_times': '',
            'schedule_interval_value': '',
            'schedule_interval_unit': '3600',
        }
    else:
        data = {
            'name': feed.name,
            'url': feed.url,
            'priority': feed.priority,
            'user_agent': feed.user_agent or '',
            'github_acceleration_enabled': 'on' if feed.github_acceleration_enabled else '',
            'github_accelerators': feed.github_accelerators or '',
            'diyp_fallback_enabled': 'on' if feed.diyp_fallback_enabled else '',
            'enabled': 'on' if feed.enabled else '',
            'schedule_mode': feed.schedule_mode,
            'schedule_times': feed.schedule_times or '',
            'schedule_interval_value': '',
            'schedule_interval_unit': '3600',
        }
        if feed.schedule_interval_seconds:
            seconds = feed.schedule_interval_seconds
            unit = next((value for value in (86400, 3600, 60) if seconds % value == 0), 1)
            data['schedule_interval_value'] = str(seconds // unit)
            data['schedule_interval_unit'] = str(unit)
    for key, maximum in (('name', 80), ('url', 2000), ('user_agent', 500)):
        if key in payload:
            data[key] = _require_text(
                payload[key], key, allow_empty=key == 'user_agent', maximum=maximum
            )
    if 'priority' in payload:
        data['priority'] = _require_int(
            payload['priority'], 'priority', minimum=0, maximum=9999
        )
    for key in ('github_acceleration_enabled', 'diyp_fallback_enabled', 'enabled'):
        if key in payload:
            data[key] = 'on' if _require_bool(payload[key], key) else ''
    if 'github_accelerators' in payload:
        value = payload['github_accelerators']
        if isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise ValueError('github_accelerators 必须是字符串或字符串数组。')
            value = '\n'.join(item.strip() for item in value if item.strip())
        elif not isinstance(value, str):
            raise ValueError('github_accelerators 必须是字符串或字符串数组。')
        data['github_accelerators'] = value.strip()
    if 'schedule_times' in payload:
        value = payload['schedule_times']
        if isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise ValueError('schedule_times 必须是字符串或字符串数组。')
            value = ','.join(item.strip() for item in value if item.strip())
        elif not isinstance(value, str):
            raise ValueError('schedule_times 必须是字符串或字符串数组。')
        data['schedule_times'] = value.strip()
    if 'schedule_mode' in payload:
        mode = payload['schedule_mode']
        if mode not in ('inherit', 'daily', 'interval'):
            raise ValueError('schedule_mode 必须是 inherit、daily 或 interval。')
        data['schedule_mode'] = mode
    if 'schedule_interval_seconds' in payload:
        seconds = payload['schedule_interval_seconds']
        if seconds is None or seconds == 0:
            data['schedule_interval_value'] = ''
        else:
            seconds = _require_int(
                seconds, 'schedule_interval_seconds', minimum=60, maximum=2592000
            )
            unit = next((value for value in (86400, 3600, 60) if seconds % value == 0), 1)
            data['schedule_interval_value'] = str(seconds // unit)
            data['schedule_interval_unit'] = str(unit)
    if 'schedule_interval_value' in payload or 'schedule_interval_unit' in payload:
        if 'schedule_interval_value' in payload:
            data['schedule_interval_value'] = str(_require_int(
                payload['schedule_interval_value'], 'schedule_interval_value', minimum=1
            ))
        if 'schedule_interval_unit' in payload:
            unit = str(payload['schedule_interval_unit'])
            if unit not in ('1', '60', '3600', '86400'):
                raise ValueError('schedule_interval_unit 必须是 1、60、3600 或 86400。')
            data['schedule_interval_unit'] = unit
    return data


@csrf_exempt
@management_view
def xmltv_feeds(request, payload):
    from .forms import XmltvFeedForm
    from .models import XmltvFeed
    from .tasks import enqueue

    action = payload.get('action', 'create')
    if action == 'delete':
        _require_confirm(payload, '删除 XMLTV 来源')
        raw_id = payload.get('id', payload.get('feed_id'))
        feed_id = _require_int(raw_id, 'id')
        feed = XmltvFeed.objects.filter(pk=feed_id).first()
        if feed is None:
            raise Http404
        name = feed.name
        feed.delete()
        return {'ok': True, 'deleted': feed_id, 'name': name}
    if action == 'refresh':
        feed_ids = []
        if 'feed_ids' in payload:
            feed_ids = _require_list(
                payload['feed_ids'], 'feed_ids', maximum=500, item_type=int
            )
        elif 'id' in payload or 'feed_id' in payload:
            feed_ids = [_require_int(
                payload.get('id', payload.get('feed_id')), 'id'
            )]
        if feed_ids and XmltvFeed.objects.filter(pk__in=feed_ids).count() != len(feed_ids):
            raise ValueError('feed_ids 包含不存在的 XMLTV 来源。')
        params = {'feed_ids': feed_ids} if feed_ids else {}
        task, created = enqueue('xmltv', params=params)
        return _task_result(task, created)
    if action not in ('create', 'update'):
        raise ValueError('action 必须是 create、update、delete 或 refresh。')
    feed = None
    if action == 'update':
        raw_id = payload.get('id', payload.get('feed_id'))
        feed_id = _require_int(raw_id, 'id')
        feed = XmltvFeed.objects.filter(pk=feed_id).first()
        if feed is None:
            raise Http404
    data = _xmltv_form_data(feed, payload)
    form = XmltvFeedForm(data, instance=feed)
    if not form.is_valid():
        raise ValueError(_form_error(form))
    with capture(
        None,
        f'管理 API {"新增" if feed is None else "更新"} XMLTV 来源：{data["name"]}',
        actor=_actor(request),
    ):
        feed = form.save()
    return {'ok': True, 'created': feed.pk is not None and action == 'create',
            'feed': _xmltv_payload(feed)}


def _queue_logo_transfer(request, payload):
    from .models import LogoMapping
    from .tasks import enqueue

    scope = payload.get('scope', 'all')
    if scope not in ('all', 'channels', 'mappings', 'default'):
        raise ValueError('scope 必须是 all、channels、mappings 或 default。')
    if 'channel_ids' in payload:
        channel_ids = _require_list(
            payload['channel_ids'], 'channel_ids', maximum=5000, item_type=int
        )
        if Channel.objects.filter(pk__in=channel_ids).count() != len(channel_ids):
            raise ValueError('channel_ids 包含不存在的频道。')
    else:
        channel_ids = list(Channel.objects.order_by('pk').values_list('pk', flat=True))
    if 'mapping_ids' in payload:
        mapping_ids = _require_list(
            payload['mapping_ids'], 'mapping_ids', maximum=5000, item_type=int
        )
        if LogoMapping.objects.filter(pk__in=mapping_ids).count() != len(mapping_ids):
            raise ValueError('mapping_ids 包含不存在的映射。')
    else:
        mapping_ids = list(LogoMapping.objects.order_by('pk').values_list('pk', flat=True))
    if scope == 'channels':
        mapping_ids = []
    elif scope == 'mappings':
        channel_ids = []
    default_value = ''
    if scope in ('all', 'default') and payload.get('include_default', True):
        from .options import request_options
        default_value = (request_options(request).get('diyp_default_logo') or '').strip()
    if scope == 'default':
        channel_ids = []
        mapping_ids = []
    if not channel_ids and not mapping_ids and not default_value:
        raise ValueError('没有可转存的台标。')
    params = {
        'channel_ids': channel_ids,
        'mapping_ids': mapping_ids,
        'base': _base_url(request),
    }
    if default_value:
        params['default_logo'] = default_value
    task, created = enqueue('logo', params=params)
    return _task_result(task, created)


@csrf_exempt
@management_view
def tasks(request, payload):
    from .models import Task
    from .tasks import enqueue

    action = payload.get('action', 'create')
    if action == 'cancel':
        raw_id = payload.get('task_id', payload.get('id'))
        task_id = _require_int(raw_id, 'task_id')
        task = Task.objects.filter(pk=task_id).first()
        if task is None:
            raise Http404
        from django.db import transaction
        from .scheduling import completed
        now = timezone.now()
        with transaction.atomic():
            cancelled = Task.objects.filter(
                pk=task_id, status='queued'
            ).update(status='cancelled', finished_at=now, summary='已取消')
            if cancelled:
                completed(task, now)
            Task.objects.filter(pk=task_id, status='running').update(
                cancel_requested=True
            )
        task.refresh_from_db()
        return {'ok': True, 'task': debug_api._task_payload(task)}
    if action == 'preview':
        from .epg_override import parse_override_params, preview_override
        return {
            'ok': True,
            **preview_override(parse_override_params(payload)),
        }
    if action == 'retry_failed':
        raw_id = payload.get('task_id', payload.get('id'))
        task_id = _require_int(raw_id, 'task_id')
        task = Task.objects.filter(pk=task_id).first()
        if task is None:
            raise Http404
        if task.kind != 'epg_override':
            raise ValueError('只有指定日期覆盖重抓任务支持重试失败项。')
        failed_by_date = {}
        for row in (task.details or []):
            if (
                row.get('override')
                and row.get('status') == 'failed'
                and isinstance(row.get('channel_id'), int)
            ):
                day = str(row.get('date') or (task.params or {}).get('date') or '')
                if day:
                    failed_by_date.setdefault(day, []).append(row['channel_id'])
        if not failed_by_date:
            raise ValueError('这次任务没有可重试的失败频道。')
        from .epg_override import parse_override_params
        retries = []
        for day, ids in sorted(failed_by_date.items()):
            params = parse_override_params({
                'date': day,
                'scope': 'channels',
                'channel_ids': list(dict.fromkeys(ids)),
                'force': True,
            })
            retry, _created = enqueue('epg_override', params=params)
            retries.append(debug_api._task_payload(retry))
        return {'ok': True, 'tasks': retries}
    if action != 'create':
        raise ValueError('action 必须是 create、preview、cancel 或 retry_failed。')

    kind = payload.get('kind')
    if kind not in (
        'epg', 'catalog', 'xml', 'xmltv', 'epg_override', 'logo',
        'backup', 'cleanup', 'retry', 'purge', 'push',
    ):
        raise ValueError('不支持的任务类型。')
    if kind == 'logo':
        return _queue_logo_transfer(request, payload)
    if kind == 'epg_override':
        from .epg_override import parse_override_params
        params = parse_override_params(payload)
        task, created = enqueue('epg_override', params=params)
        return _task_result(task, created)
    if kind == 'epg':
        source = payload.get('source', '')
        if source:
            from crawl.source_registry import registry
            if source not in registry()[0]:
                raise ValueError('来源不存在或未加载。')
        params = {}
        if 'channel_ids' in payload:
            ids = _require_list(
                payload['channel_ids'], 'channel_ids', maximum=2000, item_type=int
            )
            if Channel.objects.filter(pk__in=ids).count() != len(ids):
                raise ValueError('channel_ids 包含不存在的频道。')
            params['channel_ids'] = ids
        task, created = enqueue('epg', source=source, params=params)
        return _task_result(task, created)
    if kind == 'catalog':
        source = payload.get('source', '')
        sources = payload.get('sources')
        if source and sources:
            raise ValueError('source 与 sources 不能同时填写。')
        from crawl.source_registry import registry
        registered = set(registry()[0]) - {'xmltv'}
        if source:
            if source not in registered:
                raise ValueError('来源不存在或未加载。')
            task, created = enqueue('catalog', source=source, params={})
            return _task_result(task, created)
        if sources is not None:
            sources = _require_list(
                sources, 'sources', maximum=200, item_type=str
            )
            if any(item not in registered for item in sources):
                raise ValueError('sources 包含未加载来源。')
            task, created = enqueue('catalog', params={'sources': sources})
            return _task_result(task, created)
        task, created = enqueue('catalog', params={'all_sources': True})
        return _task_result(task, created)
    if kind == 'xml':
        task, created = enqueue('xml', params={})
        return _task_result(task, created)
    if kind == 'xmltv':
        feed_ids = payload.get('feed_ids')
        params = {}
        if feed_ids is not None:
            feed_ids = _require_list(
                feed_ids, 'feed_ids', maximum=500, item_type=int
            )
            from .models import XmltvFeed
            if XmltvFeed.objects.filter(pk__in=feed_ids).count() != len(feed_ids):
                raise ValueError('feed_ids 包含不存在的 XMLTV 来源。')
            params['feed_ids'] = feed_ids
        task, created = enqueue('xmltv', params=params)
        return _task_result(task, created)
    if kind == 'backup':
        task, created = enqueue('backup', params={})
        return _task_result(task, created)
    if kind == 'cleanup':
        from .maintenance import candidates
        from .options import options
        from datetime import timedelta
        if payload.get('automatic') is True:
            task, created = enqueue('cleanup', params={'automatic': True})
            return _task_result(task, created)
        plan = candidates()
        cutoff = (
            timezone.now() - timedelta(days=options()['cleanup_log_days'])
        ).isoformat()
        task, created = enqueue(
            'cleanup', params={'plan': plan, 'cutoff': cutoff}
        )
        return _task_result(task, created)
    if kind == 'retry':
        from .failures import eligible
        if payload.get('all') is True:
            ids = list(eligible().values_list('pk', flat=True)[:10000])
        else:
            ids = _require_list(
                payload.get('failure_ids'), 'failure_ids',
                maximum=10000, item_type=int,
            )
            valid = set(
                eligible().filter(pk__in=ids).values_list('pk', flat=True)
            )
            ids = [pk for pk in ids if pk in valid]
        if not ids:
            raise ValueError('没有可补抓的失败项。')
        task, created = enqueue('retry', params={'failure_ids': ids})
        return _task_result(task, created)
    if kind == 'purge':
        _require_confirm(payload, '删除节目单')
        from .programme_management import selection
        from django.db.models import Max
        scope = payload.get('scope')
        if scope not in ('dates', 'all'):
            raise ValueError('scope 必须是 dates 或 all。')
        params = {'scope': scope}
        if scope == 'dates':
            start = _require_text(payload.get('start'), 'start', maximum=20)
            end = _require_text(payload.get('end'), 'end', maximum=20)
            import datetime
            try:
                start_date = datetime.date.fromisoformat(start)
                end_date = datetime.date.fromisoformat(end)
            except ValueError:
                raise ValueError('start 和 end 必须是 YYYY-MM-DD 日期。') from None
            if start_date > end_date:
                raise ValueError('start 不能晚于 end。')
            params.update(start=start_date.isoformat(), end=end_date.isoformat())
        query = selection(params)
        count = query.count()
        if not count:
            raise ValueError('所选范围没有节目，无需删除。')
        params.update(
            max_pk=query.aggregate(n=Max('pk'))['n'] or 0,
            count=count,
        )
        task, created = enqueue('purge', params=params)
        return _task_result(task, created)
    if kind == 'push':
        from .git_push import config_status
        opts = request_options(request)
        ready, reason = config_status(opts)
        if not ready:
            raise ValueError(reason)
        params = {
            'automatic': False,
            'provider': opts['git_push_provider'],
            'repository': f"{opts['git_push_owner']}/{opts['git_push_repo']}",
            'branch': opts['git_push_branch'],
        }
        task, created = enqueue('push', params=params)
        return _task_result(task, created)


def _environment_payload(row, source_id):
    from .source_environment import mask_proxy
    return {
        'source_id': source_id,
        'proxies': [
            mask_proxy(value) for value in (row.proxies.splitlines() if row else [])
            if value
        ],
        'extra_env_keys': sorted((row.extra_env or {}).keys()) if row else [],
        'workers': row.workers if row else 1,
        'updated_at': row.updated_at if row else None,
    }


@csrf_exempt
@management_view
def source_environments(request, payload):
    from crawl.source_registry import discover
    from .models import SourceEnvironment
    from .source_environment import parse_extra, parse_proxies

    source_id = _require_text(payload.get('source_id'), 'source_id', maximum=20)
    sources, _errors = discover()
    if source_id not in sources:
        raise Http404
    existing = SourceEnvironment.objects.filter(source_id=source_id).first()
    if 'proxies' in payload:
        value = payload['proxies']
        if isinstance(value, list):
            if any(not isinstance(item, str) for item in value):
                raise ValueError('proxies 必须是字符串或字符串数组。')
            value = '\n'.join(value)
        elif not isinstance(value, str):
            raise ValueError('proxies 必须是字符串或字符串数组。')
        proxies = '\n'.join(parse_proxies(value))
    else:
        proxies = existing.proxies if existing else ''
    if 'extra_env' in payload:
        value = payload['extra_env']
        if isinstance(value, dict):
            if any(
                not isinstance(key, str) or not isinstance(item, str)
                for key, item in value.items()
            ):
                raise ValueError('extra_env 必须是字符串键值对象。')
            value = '\n'.join(f'{key}={item}' for key, item in value.items())
        elif not isinstance(value, str):
            raise ValueError('extra_env 必须是字符串或字符串键值对象。')
        extra_env = parse_extra(value)
    else:
        extra_env = dict(existing.extra_env or {}) if existing else {}
    if 'workers' in payload:
        workers = _require_int(payload['workers'], 'workers', maximum=8)
    else:
        workers = existing.workers if existing else 1
    action = payload.get('action', 'save')
    if action not in ('save', 'test', 'crawl', 'override'):
        raise ValueError('action 必须是 save、test、crawl 或 override。')
    should_save = action in ('save', 'crawl', 'override') or any(
        key in payload for key in ('proxies', 'extra_env', 'workers')
    )
    if should_save:
        row, _created = SourceEnvironment.objects.update_or_create(
            source_id=source_id,
            defaults={
                'proxies': proxies,
                'extra_env': extra_env,
                'workers': workers,
                'updated_by': None,
            },
        )
    else:
        row = existing
    result = {
        'ok': True,
        'environment': _environment_payload(row, source_id),
    }
    if action == 'save':
        return result
    if action == 'test':
        import subprocess
        import sys
        from .source_environment_views import limited
        if limited(source_id, 'test'):
            raise ValueError('每来源每分钟最多测试 10 次。')
        index = payload.get('index')
        if index is not None:
            index = _require_int(index, 'index', minimum=0, maximum=19)
        try:
            process = subprocess.run(
                [sys.executable, '-m', 'web.source_environment_test_runner', source_id],
                input=json.dumps({'index': index}),
                capture_output=True,
                text=True,
                timeout=55,
            )
            test_result = (
                json.loads(process.stdout)
                if process.returncode == 0
                else {'error': '测试进程异常，请检查来源和网络。'}
            )
        except subprocess.TimeoutExpired:
            test_result = {'error': '测试超时，代理未在限定时间内响应。'}
        result.update(test_result)
        result['ok'] = 'error' not in test_result
        return result
    from .tasks import enqueue
    if action == 'crawl':
        kind = 'xmltv' if source_id == 'xmltv' else 'catalog'
        task, created = enqueue(
            kind,
            source=source_id,
            params={'environment_crawl': True},
        )
        result.update(_task_result(task, created))
        return result
    from .epg_override import parse_override_params
    params = parse_override_params({
        'date': timezone.localdate().isoformat(),
        'scope': 'sources',
        'sources': [source_id],
        'force': True,
    })
    task, created = enqueue(
        'epg_override',
        source=source_id,
        params=params,
    )
    result.update(_task_result(task, created))
    return result


@csrf_exempt
@management_view
def inspections(request, payload):
    from .channel_inspection import inspect
    from .models import InspectionReport

    action = payload.get('action', 'run')
    if action == 'run':
        scope = payload.get('scope', 'enabled')
        if scope not in ('enabled', 'all'):
            raise ValueError('scope 必须是 enabled 或 all。')
        report = inspect(None, scope)
        return {
            'ok': True,
            'report': debug_api._inspection_payload(
                report, include_issues=True, limit=100
            ),
        }
    if action == 'crawl':
        report_id = _require_int(payload.get('report_id'), 'report_id')
        report = InspectionReport.objects.filter(pk=report_id).first()
        if report is None:
            raise Http404
        ids = set(_require_list(
            payload.get('channel_ids'), 'channel_ids',
            maximum=1000, item_type=int,
        ))
        valid = {
            row.get('channel_id') for row in (report.issues or [])
            if isinstance(row, dict)
        }
        if not ids or not ids <= valid:
            raise ValueError('channel_ids 必须来自本次体检报告的异常频道。')
        channels = list(
            Channel.objects.filter(pk__in=ids, ineed=1, has_epg=1)
            .values_list('pk', flat=True)
        )
        if not channels:
            raise ValueError('所选频道当前未启用节目抓取。')
        from .tasks import enqueue
        if payload.get('override') is True:
            from .epg_override import parse_override_params
            params = parse_override_params({
                'date': report.day.isoformat(),
                'scope': 'channels',
                'channel_ids': channels,
                'force': True,
            })
            task, created = enqueue('epg_override', params=params)
        else:
            task, created = enqueue('epg', params={
                'channel_ids': channels,
                'inspection': report.pk,
            })
        return _task_result(task, created)
    raise ValueError('action 必须是 run 或 crawl。')


@csrf_exempt
@management_view
def maintenance(request, payload):
    from .tasks import enqueue
    from datetime import timedelta

    action = payload.get('action', 'backup')
    if action == 'retry':
        from .failures import eligible
        if payload.get('all') is True:
            ids = list(eligible().values_list('pk', flat=True)[:10000])
        else:
            ids = _require_list(
                payload.get('failure_ids'), 'failure_ids',
                maximum=10000, item_type=int,
            )
            valid = set(eligible().filter(pk__in=ids).values_list('pk', flat=True))
            ids = [pk for pk in ids if pk in valid]
        if not ids:
            raise ValueError('没有可补抓的失败项。')
        task, created = enqueue('retry', params={'failure_ids': ids})
        return _task_result(task, created)
    if action == 'backup':
        task, created = enqueue('backup', params={})
        return _task_result(task, created)
    if action in ('cleanup_preview', 'cleanup'):
        from .maintenance import candidates
        from .options import options
        plan = candidates()
        cutoff = (
            timezone.now() - timedelta(days=options()['cleanup_log_days'])
        ).isoformat()
        if action == 'cleanup_preview':
            return {
                'ok': True,
                'count': len(plan),
                'size': sum(row.get('size', 0) for row in plan),
                'plan': plan[:100],
                'cutoff': cutoff,
            }
        _require_confirm(payload, '清理日志与缓存')
        task, created = enqueue(
            'cleanup',
            params={'plan': plan, 'cutoff': cutoff},
        )
        return _task_result(task, created)
    raise ValueError('action 必须是 backup、retry、cleanup_preview 或 cleanup。')


@csrf_exempt
@management_view
def files(request, payload):
    from .file_manager import (
        MAX_EDIT_BYTES, MAX_UPLOAD_BYTES, MAX_UPLOAD_TOTAL,
        create_directory, delete_paths, prune_files, query_directory,
        read_text, rename_path, upload_files, write_text,
    )

    action = payload.get('action', 'list')
    if action == 'list':
        return {'ok': True, **query_directory(payload)}
    dry_run = _require_bool(payload.get('dry_run', False), 'dry_run')
    confirm = _require_bool(payload.get('confirm', False), 'confirm')
    if action == 'delete':
        paths = _require_list(
            payload.get('paths'), 'paths', maximum=500, item_type=str,
        )
        recursive = _require_bool(payload.get('recursive', False), 'recursive')
        return delete_paths(
            paths, confirm=confirm, dry_run=dry_run, recursive=recursive,
        )
    if action == 'prune':
        path = _require_text(payload.get('path'), 'path', maximum=1000)
        limit = (
            _require_int(payload['limit'], 'limit', maximum=5000)
            if 'limit' in payload else 1000
        )
        return prune_files(
            path,
            older_than_days=payload.get('older_than_days'),
            keep_latest=payload.get('keep_latest'),
            extensions=payload.get('extensions'),
            limit=limit,
            dry_run=dry_run,
            confirm=confirm,
        )
    if action == 'read':
        path = _require_text(payload.get('path'), 'path', maximum=1000)
        return {'ok': True, **read_text(path)}
    if action == 'write':
        _require_confirm(payload, '写入文件')
        path = _require_text(payload.get('path'), 'path', maximum=1000)
        content = payload.get('content')
        if not isinstance(content, str):
            raise ValueError('content 必须是字符串。')
        if len(content.encode('utf-8')) > MAX_EDIT_BYTES:
            raise ValueError('content 超过 2 MiB 上限。')
        create = _require_bool(payload.get('create', True), 'create')
        return {'ok': True, 'file': write_text(path, content, create=create)}
    if action == 'mkdir':
        _require_confirm(payload, '新建目录')
        path = _require_text(payload.get('path'), 'path', maximum=1000)
        name = _require_text(payload.get('name'), 'name', maximum=200)
        return {'ok': True, 'directory': create_directory(path, name)}
    if action == 'rename':
        _require_confirm(payload, '重命名')
        path = _require_text(payload.get('path'), 'path', maximum=1000)
        name = _require_text(payload.get('name'), 'name', maximum=200)
        return {'ok': True, 'item': rename_path(path, name)}
    if action == 'upload':
        _require_confirm(payload, '上传文件')
        import base64
        import binascii
        from django.core.files.uploadedfile import SimpleUploadedFile
        path = _require_text(payload.get('path'), 'path', maximum=1000)
        items = _require_list(
            payload.get('files'), 'files',
            maximum=20, item_type=dict,
        )
        uploads = []
        total = 0
        for item in items:
            name = _require_text(item.get('name'), 'name', maximum=200)
            encoded = item.get('content_base64')
            if not isinstance(encoded, str):
                raise ValueError('files 中每一项都需要 content_base64。')
            if len(encoded) > (MAX_UPLOAD_BYTES * 4 // 3) + 16:
                raise ValueError(f'{name} 超过单文件 50 MiB 上限。')
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise ValueError(f'{name} 的 content_base64 无效。') from None
            total += len(raw)
            if total > MAX_UPLOAD_TOTAL:
                raise ValueError('本次上传总大小超过 200 MiB 上限。')
            uploads.append(SimpleUploadedFile(name, raw))
        overwrite = _require_bool(payload.get('overwrite', False), 'overwrite')
        return {
            'ok': True,
            'files': upload_files(path, uploads, overwrite=overwrite),
        }
    raise ValueError('action 必须是 list、read、write、mkdir、rename、upload、delete 或 prune。')


@csrf_exempt
@management_view
def code_update(request, payload):
    from .code_update import apply_update, check_latest

    action = payload.get('action')
    if action == 'check':
        return {'ok': True, **check_latest(force=True)}
    if action == 'apply':
        _require_confirm(payload, '升级程序代码')
        return {'ok': True, **apply_update(restart=True)}
    raise ValueError('action 必须是 check 或 apply。')


@csrf_exempt
@management_view
def catalog_changes(request, payload):
    from .catalog_changes import apply as apply_changes
    from .catalog_changes import preview as preview_changes
    from .models import CatalogChange

    action = payload.get('action')
    if action not in (
        'replace_ids', 'sync_names', 'disable_removed',
        'add_channels', 'dismiss',
    ):
        raise ValueError('action 必须是 replace_ids、sync_names、disable_removed、add_channels 或 dismiss。')
    ids = _require_list(
        payload.get('ids'), 'ids', maximum=200, item_type=int
    )
    pending = CatalogChange.objects.filter(pk__in=ids)
    if pending.count() != len(ids) or pending.exclude(status='pending').exists():
        raise ValueError('所选变更记录已处理、删除或不存在。')
    rows, token = preview_changes(ids, action, None, trusted=True)
    if payload.get('dry_run') is True:
        return {'ok': True, 'dry_run': True, 'planned': rows}
    _require_confirm(payload, '应用目录变更')
    with capture(
        None,
        f'管理 API 处理目录变更：{action}',
        actor=_actor(request),
    ):
        events, channels = apply_changes(token, None, trusted=True)
    return {
        'ok': True,
        'events': events,
        'channels': channels,
    }


@csrf_exempt
@management_view
def change_undo(request, payload, pk):
    from .change_history import undo
    from .models import ChangeSet
    _require_confirm(payload, '撤销修改')
    if not ChangeSet.objects.filter(pk=pk).exists():
        raise Http404
    change = undo(
        pk,
        None,
        actor=_actor(request),
        trusted=True,
    )
    change.refresh_from_db()
    return {
        'ok': True,
        'change': debug_api._change_payload(change, include_entries=True),
    }


@csrf_exempt
@management_view
def notifications_test(request, payload):
    from .notifications import queue_test
    event = queue_test(None, actor=_actor(request))
    return {
        'ok': True,
        'event': {
            'id': event.pk,
            'phase': event.phase,
            'status': event.status,
        },
    }
