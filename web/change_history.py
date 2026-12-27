"""Committed configuration changes, grouped by operation, with conflict-safe undo."""
from contextlib import contextmanager
from contextvars import ContextVar
import copy
import datetime
import json
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.signals import pre_save, post_save, post_delete
from django.utils import timezone

from .models import ChangeSet, Channel, RuntimeConfig

_current = ContextVar('configuration_change', default=None)
CHANNEL_FIELDS = ('name','tvg_name','tvg_id','sort','sort_order','logo','channel_id','source',
                  'has_epg','ineed','recrawl','last_program_date','descr','remark','patten')
SENSITIVE = ('secret','password','token','webhook_url','credential','proxy','proxies')


def snapshot(obj):
    if isinstance(obj, Channel):
        values = {key: getattr(obj, key) for key in CHANNEL_FIELDS}
        if isinstance(values.get('last_program_date'), datetime.date):
            values['last_program_date'] = values['last_program_date'].isoformat()
        return values
    values = {field.name: getattr(obj, field.name) for field in obj._meta.concrete_fields
              if field.name not in ('id','options','last_daily_full_refresh')}
    from .options import options
    for key, value in options(obj).items():
        if not any(word in key.lower() for word in SENSITIVE):
            values['options.' + key] = copy.deepcopy(value)
    return values


def _append(state, model, pk, label, before, after, operation):
    key = (model, pk)
    previous = state['entries'].get(key)
    if previous:
        previous['after'] = after
        if operation == 'delete': previous['operation'] = 'delete'
    else:
        state['entries'][key] = {'model': model, 'pk': pk, 'label': str(label)[:160],
                                 'before': before, 'after': after, 'operation': operation}


def record(obj, before, after, operation='update'):
    state = _current.get()
    if state is None or before == after:
        return
    args = (state, obj._meta.model_name, obj.pk, str(obj), copy.deepcopy(before), copy.deepcopy(after), operation)
    transaction.on_commit(lambda: _append(*args))


@contextmanager
def capture(user, title, actor=''):
    if _current.get() is not None:
        yield
        return
    state = {'entries': {}, 'actor': str(actor or '')[:120]}
    token = _current.set(state)
    try:
        yield
    finally:
        _current.reset(token)
        def persist():
            entries = []
            for entry in state['entries'].values():
                if entry['before']==entry['after']: continue
                if entry['operation'] == 'update':
                    keys = {key for key in entry['before'].keys() | entry['after'].keys()
                            if entry['before'].get(key) != entry['after'].get(key)}
                    if not keys: continue
                    entry = {**entry, 'before': {key: entry['before'].get(key) for key in keys},
                             'after': {key: entry['after'].get(key) for key in keys}}
                entries.append(entry)
            if entries:
                from .db_retry import write_transaction
                with write_transaction():
                    ChangeSet.objects.create(
                        user=user,
                        actor=state['actor'],
                        title=str(title)[:180],
                        entries=entries,
                    )
        transaction.on_commit(persist)


def bulk_change(rows, fields, apply):
    """Wrap existing bulk SQL operations, which do not emit model save signals."""
    from .db_retry import write_transaction
    with write_transaction():
        rows = list(rows)
        before = {row.pk: snapshot(row) for row in rows} if _current.get() else {}
        result = apply()
        if before:
            for obj in Channel.objects.filter(pk__in=before):
                after={**before[obj.pk],**{key:getattr(obj,key) for key in fields}}
                record(obj, before[obj.pk], after)
    return result


def _before(sender, instance, raw=False, **kwargs):
    if raw or _current.get() is None: return
    old = sender.objects.filter(pk=instance.pk).first() if instance.pk else None
    instance._history_before = snapshot(old) if old else None


def _after(sender, instance, created=False, raw=False, update_fields=None, **kwargs):
    if not raw and _current.get() is not None:
        before = getattr(instance, '_history_before', None)
        saved = instance if update_fields is None else sender.objects.get(pk=instance.pk)
        record(instance, before or {}, snapshot(saved), 'create' if created else 'update')


def _deleted(sender, instance, **kwargs):
    record(instance, snapshot(instance), {}, 'delete')


def connect():
    for model in (Channel, RuntimeConfig):
        pre_save.connect(_before, sender=model, dispatch_uid='history-before-' + model.__name__)
        post_save.connect(_after, sender=model, dispatch_uid='history-after-' + model.__name__)
        post_delete.connect(_deleted, sender=model, dispatch_uid='history-delete-' + model.__name__)


class ChangeHistoryMiddleware:
    def __init__(self, get_response): self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        from .path_config import active_prefixes
        admin_base = f"/{active_prefixes()['admin_prefix']}/"
        if (request.method not in ('GET','HEAD','OPTIONS') and request.path.startswith(admin_base)
                and user and user.is_active and (user.is_staff or user.is_superuser)):
            with capture(user, request.path):
                return self.get_response(request)
        return self.get_response(request)


MODELS = {'channel': Channel, 'runtimeconfig': RuntimeConfig}

OPERATIONS = {
    'settings/': '保存系统设置',
    'operations/': '更新抓取计划',
    'catalog-changes/': '处理来源目录变更',
    'channels/reorder/': '调整频道顺序',
    'channels/transfer/': '导入频道',
    'channel-aliases/': '批量更新频道别名',
    'web/channel/': '编辑频道列表',
    'web/channel/add/': '新增频道',
    'web/channel_list/': '整理来源频道',
    'catalog/': '导入来源目录',
}


def admin_path_prefixes():
    from .path_config import active_prefixes
    current = active_prefixes()['admin_prefix']
    return tuple(dict.fromkeys((current, 'admin')))


def _admin_relative(title):
    for prefix in admin_path_prefixes():
        base = f'/{prefix}/'
        if title.startswith(base):
            return title[len(base):]
    return None


def operation_label(title):
    relative = _admin_relative(title)
    if relative in OPERATIONS:
        return OPERATIONS[relative]
    if relative is not None:
        match = re.fullmatch(r'(?:web/channel|channels|changes)/(\d+)/(change|delete|quick)?/?', relative)
        if match:
            action = {'quick': '快速编辑频道', 'change': '编辑频道', 'delete': '删除频道', None: '撤销修改'}
            return action[match[2]]
        return '修改频道配置'
    return title


def operator_label(change):
    if getattr(change, 'actor', ''):
        return change.actor
    if getattr(change, 'user_id', None) and getattr(change, 'user', None):
        return change.user.get_username() or '未知账号'
    title = str(getattr(change, 'title', '') or '')
    if title.startswith(('管理 API', 'AI 管理 API')):
        return 'AI 管理 API'
    return '账号已删除'


def changed_fields(model, before, after):
    return [{'name': field_label(model, key), 'before': display_value(before.get(key)),
             'after': display_value(after.get(key))}
            for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]


def field_label(model, key):
    if key.startswith('options.'):
        from .settings_form import SPECS
        return {
            'diyp_default_logo': 'DIYP 默认台标',
        }.get(
            key[8:],
            next((label for name,label,*_ in SPECS if name==key[8:]),key[8:]),
        )
    return str(MODELS[model]._meta.get_field(key).verbose_name)


def display_value(value):
    if value is None or value == '':return '未设置'
    if isinstance(value,bool):return '是' if value else '否'
    if isinstance(value,(dict,list)):return json.dumps(value,ensure_ascii=False,indent=2,default=str)
    return str(value)


def reversible(change):
    return not change.undone_at and bool(change.entries) and all(
        row.get('operation') == 'update' and row.get('model') in MODELS for row in change.entries)


def undo(change_id, user, *, actor='', trusted=False):
    from .db_retry import write_transaction
    if not trusted and (user is None or not user.has_perm('web.change_changeset')):
        raise PermissionDenied
    with write_transaction():
        change = ChangeSet.objects.select_for_update().get(pk=change_id)
        if not reversible(change):
            raise ValidationError('此记录已撤销，或包含新增／删除操作；新增与删除仅记录，不支持直接撤销。')
        plans = []
        for entry in change.entries:
            model = MODELS[entry['model']]
            if not trusted and not user.has_perm('web.change_' + entry['model']):
                raise PermissionDenied
            obj = model.objects.select_for_update().filter(pk=entry['pk']).first()
            if obj is None: raise ValidationError('对象已删除，整次撤销已取消。')
            current = snapshot(obj)
            if any(current.get(key) != value for key, value in entry['after'].items()):
                raise ValidationError(f'{entry["label"]} 的相关字段已被后续修改，整次撤销已取消。')
            for key, value in entry['before'].items():
                if key.startswith('options.'):
                    obj.options = {**obj.options, key[8:]: value}
                else:
                    if model is Channel and key not in CHANNEL_FIELDS:
                        raise ValidationError('记录字段不受支持。')
                    if model is Channel and key == 'last_program_date' and isinstance(value, str):
                        try:
                            value = datetime.date.fromisoformat(value)
                        except ValueError:
                            raise ValidationError('修改记录中的日期无效，无法撤销。') from None
                    setattr(obj, key, value)
            obj.full_clean()
            if isinstance(obj, RuntimeConfig):
                from .settings_form import SettingsForm
                initial = SettingsForm(instance=obj)
                validation = SettingsForm({key:initial[key].value() for key in initial.fields},instance=obj)
                if not validation.is_valid():
                    labels = [validation.fields[key].label if key in validation.fields else '关联参数' for key in validation.errors]
                    raise ValidationError('恢复后的设置与当前其他参数冲突，请先检查：'+'、'.join(labels))
            plans.append(obj)
        with capture(user, '撤销修改 #' + str(change.pk), actor=actor):
            for obj in plans:
                obj.save()
        if any(isinstance(obj, RuntimeConfig) for obj in plans):
            from .path_config import reload_urls
            reload_urls()
        change.undone_at = timezone.now()
        change.undone_by = user
        change.undone_actor = str(actor or '')[:120]
        change.save(update_fields=['undone_at','undone_by','undone_actor'])
        if trusted or (user is not None and user.has_perm('web.add_task')):
            from .tasks import enqueue
            transaction.on_commit(lambda: enqueue('xml', user=user, params={'undo_change':change.pk}), robust=True)
        return change
