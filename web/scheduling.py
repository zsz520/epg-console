"""Persistent, coalescing schedules for the single locked worker."""
import datetime
import hashlib
import json
import re
from zoneinfo import ZoneInfo
from django.db import transaction
from django.utils import timezone
from .models import AutoScheduleState, Task
from .runtime_config import get_config

ZONE = ZoneInfo('Asia/Shanghai')


def parse_times(value):
    result = set()
    for part in re.split(r'[\s,，;；]+', value.strip()):
        if not part:
            continue
        if not re.fullmatch(r'\d{1,2}:\d{2}', part):
            raise ValueError('请使用 24 小时制 HH:MM，例如 06:00,12:30,18:00。')
        hour, minute = map(int, part.split(':'))
        if hour > 23 or minute > 59:
            raise ValueError('时间须在 00:00 至 23:59 之间。')
        result.add(f'{hour:02d}:{minute:02d}')
    if len(result) > 48:
        raise ValueError('每天最多设置 48 个时间点。')
    return sorted(result)


def spec(config, kind):
    enabled, interval, on_start = {
        'epg': ('auto_crawl', 'interval_seconds', 'crawl_on_start'),
        'catalog': ('auto_catalog', 'catalog_interval_seconds', 'catalog_on_start'),
        'xmltv': ('auto_xmltv', 'xmltv_interval_seconds', 'xmltv_on_start'),
    }[kind]
    return dict(enabled=getattr(config, enabled), mode=getattr(config, kind + '_schedule_mode'),
                seconds=getattr(config, interval), times=parse_times(getattr(config, kind + '_schedule_times')),
                on_start=getattr(config, on_start))


def signature(plan):
    active={'enabled':plan['enabled'],'mode':plan['mode']}
    key='times' if plan['mode']=='daily' else 'seconds'
    active[key]=plan[key]
    return json.dumps(active, sort_keys=True)


def matches(state, plan):
    try:
        # 2.9 stored inactive fields too. Preserve its next run on upgrade.
        return signature(json.loads(state.signature)) == signature(plan)
    except (ValueError, KeyError, TypeError):
        return False


def next_daily(now, times, include_minute=False):
    local = now.astimezone(ZONE)
    threshold = local.replace(second=0, microsecond=0) if include_minute else local
    for offset in (0, 1):
        day = local.date() + datetime.timedelta(days=offset)
        for value in times:
            hour, minute = map(int, value.split(':'))
            candidate = datetime.datetime.combine(day, datetime.time(hour, minute), ZONE)
            if (include_minute and candidate >= threshold) or (not include_minute and candidate > threshold):
                return candidate
    raise ValueError('每天定时至少需要一个时间点。')


def initial_run(plan, now, first, kind):
    if plan['mode'] == 'daily':
        return next_daily(now, plan['times'], include_minute=True)
    if first:
        # Preserve the legacy automatic EPG completion anchor on upgrade.
        latest = next((task for task in Task.objects.filter(kind=kind, source='', requested_by__isnull=True)
                       .exclude(params__has_key='auto_disabled_channel').order_by('-created_at')
                       if not task.params.get({'xmltv':'feed_ids','catalog':'sources'}.get(kind,'channel_ids'))), None)
        if latest:
            return (latest.finished_at or latest.created_at) + datetime.timedelta(seconds=plan['seconds'])
        if plan['on_start']:
            return now
    return now + datetime.timedelta(seconds=plan['seconds'])


def _has_pending_feed(feed_id):
    for task in Task.objects.filter(kind='xmltv', source='', status__in=['queued', 'running']):
        ids = task.params.get('feed_ids')
        if not ids or str(feed_id) in {str(value) for value in ids}:
            return True
    return False


def _tick_feed(feed, config, now):
    plan = {'enabled': bool(config.auto_xmltv and feed.enabled), 'mode': feed.schedule_mode,
            'seconds': feed.schedule_interval_seconds or config.xmltv_interval_seconds,
            'times': parse_times(feed.schedule_times) if feed.schedule_mode == 'daily' else [],
            'on_start': config.xmltv_on_start}
    plan['enabled'] = plan['enabled'] and plan['mode'] != 'inherit'
    fingerprint = signature(plan)
    with transaction.atomic():
        feed = type(feed).objects.select_for_update().get(pk=feed.pk)
        if not plan['enabled']:
            if feed.schedule_signature != fingerprint or feed.schedule_next_run is not None:
                type(feed).objects.filter(pk=feed.pk).update(schedule_signature=fingerprint, schedule_next_run=None)
            return
        if feed.schedule_signature != fingerprint or feed.schedule_next_run is None:
            first = not bool(feed.schedule_signature)
            next_run = (next_daily(now, plan['times'], include_minute=True) if plan['mode'] == 'daily'
                        else now if first and plan['on_start']
                        else now + datetime.timedelta(seconds=plan['seconds']))
            type(feed).objects.filter(pk=feed.pk).update(schedule_signature=fingerprint, schedule_next_run=next_run)
            feed.schedule_next_run = next_run
            feed.schedule_signature = fingerprint
        if now < feed.schedule_next_run:
            return
        pending = _has_pending_feed(feed.pk)
        if not pending:
            Task.objects.create(kind='xmltv', params={
                'automatic': True, 'schedule_scope': 'feed', 'feed_ids': [feed.pk]})
        if plan['mode'] == 'daily':
            type(feed).objects.filter(pk=feed.pk).update(
                schedule_next_run=next_daily(now, plan['times']))


def _tick_xmltv(now, config):
    from .models import XmltvFeed
    feeds = list(XmltvFeed.objects.filter(enabled=True).order_by('pk'))
    inherited_ids = [feed.pk for feed in feeds if feed.schedule_mode == 'inherit']
    plan = spec(config, 'xmltv')
    plan['enabled'] = bool(plan['enabled'] and inherited_ids)
    fingerprint = signature(plan)
    with transaction.atomic():
        state = AutoScheduleState.objects.select_for_update().filter(pk='xmltv').first()
        if not plan['enabled']:
            if state and state.signature != fingerprint:
                state.signature = fingerprint
                state.save(update_fields=['signature'])
            for task in Task.objects.filter(kind='xmltv', source='', status='queued',
                                            params__schedule_scope='global'):
                if task.params.get('feed_ids') != inherited_ids:
                    task.params = {**task.params, 'feed_ids': inherited_ids}
                    if inherited_ids:
                        task.save(update_fields=['params'])
                    else:
                        task.status = 'cancelled'
                        task.summary = '没有继承全局计划的启用 XMLTV 来源，自动任务已取消。'
                        task.finished_at = now
                        task.save(update_fields=['status', 'summary', 'finished_at'])
        else:
            if not state or not matches(state, plan):
                first = state is None
                state, _ = AutoScheduleState.objects.update_or_create(kind='xmltv', defaults={
                    'signature': fingerprint, 'next_run': initial_run(plan, now, first, 'xmltv')})
            if now >= state.next_run:
                pending = False
                for task in Task.objects.filter(kind='xmltv', source='', status__in=['queued', 'running']):
                    task_ids = task.params.get('feed_ids')
                    if not task_ids or set(inherited_ids).issubset({int(value) for value in task_ids}):
                        pending = True
                        break
                if not pending:
                    Task.objects.create(kind='xmltv', params={
                        'automatic': True, 'schedule_scope': 'global', 'feed_ids': inherited_ids})
                if plan['mode'] == 'daily':
                    state.next_run = next_daily(now, plan['times'])
                    state.save(update_fields=['next_run'])
                elif not pending:
                    state.next_run = now + datetime.timedelta(seconds=plan['seconds'])
                    state.save(update_fields=['next_run'])
            for task in Task.objects.filter(kind='xmltv', source='', status='queued',
                                            params__schedule_scope='global'):
                if task.params.get('feed_ids') != inherited_ids:
                    task.params = {**task.params, 'feed_ids': inherited_ids}
                    task.save(update_fields=['params'])
    for feed in feeds:
        if feed.schedule_mode != 'inherit':
            _tick_feed(feed, config, now)


def _rolling_sources():
    try:
        from crawl.source_registry import registry
        sources, _ = registry()
    except Exception:
        return []
    result = []
    for source_id, source in sorted(sources.items()):
        seconds = getattr(source, 'refresh_seconds', None)
        if (
            source_id != 'xmltv'
            and type(seconds) is int
            and 60 <= seconds <= 86400
        ):
            result.append((source_id, source.name, seconds))
    return result


def _rolling_channel_ids(source_id):
    from .catalog import parse_mapping_entries
    from .models import Channel
    identifiers = []
    for channel in Channel.objects.filter(ineed=1, has_epg=1).only(
        'pk', 'channel_id'
    ).iterator():
        try:
            if any(
                source == source_id
                for source, _ in parse_mapping_entries(channel.channel_id)
            ):
                identifiers.append(channel.pk)
        except Exception:
            continue
    return identifiers


def _pending_rolling_cover(source_id):
    for task in Task.objects.filter(
        kind='epg', status__in=['queued', 'running']
    ).only('source', 'params').iterator():
        if task.source == source_id:
            return True
        if not task.source and not task.params.get('channel_ids'):
            return True
    return False


def _rolling_state_key(source_id):
    key = f'rolling:{source_id}'
    if len(key) <= 20:
        return key
    return 'roll:' + hashlib.sha1(
        source_id.encode('utf-8'), usedforsecurity=False,
    ).hexdigest()[:15]


def _tick_rolling(now, config):
    """Refresh sources whose upstream only publishes a rolling current day."""
    if not config.auto_crawl:
        for task in Task.objects.filter(kind='epg', status='queued'):
            if not task.params.get('rolling_refresh'):
                continue
            task.status = 'cancelled'
            task.summary = '自动抓取已关闭，滚动补全任务已取消。'
            task.finished_at = now
            task.save(update_fields=['status', 'summary', 'finished_at'])
        return
    for source_id, _name, seconds in _rolling_sources():
        state_key = _rolling_state_key(source_id)
        fingerprint = f'rolling:{seconds}'
        with transaction.atomic():
            state = AutoScheduleState.objects.filter(pk=state_key).first()
            if not state or state.signature != fingerprint:
                state, _ = AutoScheduleState.objects.update_or_create(
                    pk=state_key,
                    defaults={'signature': fingerprint, 'next_run': now},
                )
            if now < state.next_run:
                continue
            if not _pending_rolling_cover(source_id):
                identifiers = _rolling_channel_ids(source_id)
                if identifiers:
                    Task.objects.create(
                        kind='epg',
                        source=source_id,
                        params={
                            'automatic': True,
                            'rolling_refresh': True,
                            'environment_crawl': True,
                            'channel_ids': identifiers,
                        },
                    )
            state.next_run = now + datetime.timedelta(seconds=seconds)
            state.save(update_fields=['next_run'])


def tick(now=None):
    """Called between jobs and while a child runs, never executes network I/O."""
    now = now or timezone.now()
    config = get_config()
    for kind in ('epg', 'catalog', 'xmltv'):
        if kind == 'xmltv':
            _tick_xmltv(now, config)
            continue
        plan = spec(config, kind)
        fingerprint = signature(plan)
        with transaction.atomic():
            state = AutoScheduleState.objects.filter(pk=kind).first()
            if not plan['enabled']:
                if state and state.signature != fingerprint:
                    state.signature = fingerprint
                    state.save(update_fields=['signature'])
                continue
            if not state or not matches(state,plan):
                first = state is None
                state, _ = AutoScheduleState.objects.update_or_create(kind=kind, defaults={
                    'signature': fingerprint, 'next_run': initial_run(plan, now, first, kind)})
            if now < state.next_run:
                continue
            # A whole-source manual task covers the same work as an automatic
            # one, regardless of creator or parameters. Partial tasks stay separate.
            pending = Task.objects.filter(kind=kind, source='', status__in=['queued', 'running'])
            pending = any(not t.params.get({'xmltv':'feed_ids','catalog':'sources'}.get(kind,'channel_ids')) for t in pending)
            if not pending:
                Task.objects.create(kind=kind, params={'automatic': True})
            if plan['mode'] == 'daily':
                # Missed slots coalesce into at most one job, including restarts.
                state.next_run = next_daily(now, plan['times'])
                state.save(update_fields=['next_run'])
            elif not pending:
                state.next_run = now + datetime.timedelta(seconds=plan['seconds'])
                state.save(update_fields=['next_run'])

    _tick_rolling(now, config)
    from .failures import queue_due
    from .maintenance import schedule_maintenance
    queue_due(now)
    schedule_maintenance(now)
    from .notifications import tick as notification_tick
    notification_tick(now)


def completed(task, now=None):
    """Interval schedules wait a full interval after a whole-source job finishes."""
    if task.kind == 'epg' and task.params.get('rolling_refresh'):
        now = now or timezone.now()
        seconds = next(
            (
                value
                for source_id, _name, value in _rolling_sources()
                if source_id == task.source
            ),
            None,
        )
        if seconds:
            AutoScheduleState.objects.filter(
                pk=_rolling_state_key(task.source),
                signature=f'rolling:{seconds}',
            ).update(next_run=now + datetime.timedelta(seconds=seconds))
        return
    if task.kind == 'epg' and not task.source and not task.params.get('channel_ids'):
        now = now or timezone.now()
        if task.status in ('success', 'partial'):
            for source_id, _name, seconds in _rolling_sources():
                AutoScheduleState.objects.filter(
                    pk=_rolling_state_key(source_id),
                    signature=f'rolling:{seconds}',
                ).update(next_run=now + datetime.timedelta(seconds=seconds))
        return
    if task.kind == 'xmltv':
        now = now or timezone.now()
        config = get_config()
        scope = task.params.get('schedule_scope')
        from .models import XmltvFeed
        task_ids = task.params.get('feed_ids')
        selected = XmltvFeed.objects.filter(enabled=True)
        if task.source:
            return
        if scope not in ('feed', 'global'):
            selected = selected.none()
        elif task_ids:
            selected = selected.filter(pk__in=task_ids)
        for feed in selected.filter(schedule_mode__in=('interval', 'daily')):
            if not config.auto_xmltv:
                continue
            plan = {'enabled': True, 'mode': feed.schedule_mode,
                    'seconds': feed.schedule_interval_seconds or config.xmltv_interval_seconds,
                    'times': parse_times(feed.schedule_times) if feed.schedule_mode == 'daily' else []}
            updates = {'schedule_signature': signature(plan)}
            if feed.schedule_mode == 'interval':
                updates['schedule_next_run'] = now + datetime.timedelta(seconds=plan['seconds'])
            else:
                updates['schedule_next_run'] = next_daily(now, plan['times'])
            XmltvFeed.objects.filter(pk=feed.pk).update(**updates)
        inherited_ids = list(XmltvFeed.objects.filter(enabled=True, schedule_mode='inherit')
                             .values_list('pk', flat=True))
        covers_global = not task_ids or set(inherited_ids).issubset({int(value) for value in task_ids})
        if config.auto_xmltv and inherited_ids and covers_global and scope in ('global', None):
            plan = spec(config, 'xmltv')
            fingerprint = signature({**plan, 'enabled': True})
            if plan['mode'] == 'interval':
                AutoScheduleState.objects.filter(pk='xmltv', signature=fingerprint).update(
                    next_run=now + datetime.timedelta(seconds=plan['seconds']))
        return
    if task.kind not in ('epg', 'catalog') or task.source or task.params.get('channel_ids') or task.params.get('feed_ids') or task.params.get('sources'):
        return
    now = now or timezone.now()
    plan = spec(get_config(), task.kind)
    if plan['enabled'] and plan['mode'] == 'interval':
        AutoScheduleState.objects.filter(pk=task.kind).update(
            signature=signature(plan), next_run=now + datetime.timedelta(seconds=plan['seconds']))


def summaries(config=None, now=None):
    config = config or get_config()
    now = now or timezone.now()
    result = []
    for kind, label in [('epg', '节目单'), ('catalog', '频道列表'), ('xmltv', 'XMLTV 来源')]:
        plan = spec(config, kind)
        feed_ids = []
        if kind == 'xmltv':
            from .models import XmltvFeed
            feeds = list(XmltvFeed.objects.filter(enabled=True).order_by('pk'))
            feed_ids = [feed.pk for feed in feeds if feed.schedule_mode == 'inherit']
            plan['enabled'] = bool(plan['enabled'] and feed_ids)
        state = AutoScheduleState.objects.filter(pk=kind).first()
        due = state.next_run if state and matches(state,plan) else None
        pending = None
        for task in Task.objects.filter(kind=kind,source='',status__in=['queued','running']).order_by('pk'):
            selected = task.params.get({'xmltv':'feed_ids','catalog':'sources'}.get(kind,'channel_ids'))
            covers = (not selected or (kind == 'xmltv' and bool(feed_ids)
                                       and set(feed_ids).issubset({int(value) for value in selected})))
            if covers:
                pending = task
                break
        if pending and plan['mode']=='interval': due=None
        if kind == 'xmltv':
            feed_dues = ([feed.schedule_next_run for feed in feeds
                          if feed.schedule_mode != 'inherit' and feed.schedule_next_run]
                         if config.auto_xmltv else [])
            if plan['enabled'] and due:
                feed_dues.append(due)
            due = min(feed_dues) if feed_dues else None
            enabled = bool(config.auto_xmltv and feeds)
        else:
            enabled = plan['enabled']
        result.append({'label': label, 'enabled': enabled,
                       'pending':pending.get_status_display() if pending else '',
                       'next_run': due.astimezone(ZONE) if due else None,
                       'waiting': bool(due and due <= now)})
    for source_id, name, seconds in _rolling_sources():
        state = AutoScheduleState.objects.filter(
            pk=_rolling_state_key(source_id),
            signature=f'rolling:{seconds}',
        ).first()
        pending = next(
            (
                task for task in Task.objects.filter(
                    kind='epg',
                    source=source_id,
                    status__in=['queued', 'running'],
                ).order_by('pk')
                if task.params.get('rolling_refresh')
            ),
            None,
        )
        due = state.next_run if state else None
        result.append({
            'label': f'{name}滚动补全',
            'enabled': bool(config.auto_crawl),
            'pending': pending.get_status_display() if pending else '',
            'next_run': due.astimezone(ZONE) if due else None,
            'waiting': bool(due and due <= now),
        })
    return result
