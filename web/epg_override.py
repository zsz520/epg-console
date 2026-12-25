"""Force re-fetch one date for a selected channel scope and replace that date."""
import datetime
import os
from pathlib import Path

from django.core.exceptions import ValidationError
from django.utils import timezone

MIN_DATE = datetime.date(2000, 1, 1)
MAX_DATE = datetime.date(2100, 12, 31)
SCOPES = ('all', 'categories', 'channels')


def _values(data, key):
    if hasattr(data, 'getlist'):
        return data.getlist(key)
    value = data.get(key, [])
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value] if value not in (None, '') else []


def resolve_channels(params):
    from .channel_categories import matching
    from .models import Channel
    rows = Channel.objects.filter(ineed=1, has_epg=1).order_by('name', 'pk')
    scope = params.get('scope', 'all')
    if scope == 'all':
        return list(rows)
    if scope == 'categories':
        categories = params.get('categories') or []
        return list(rows.filter(matching(categories))) if categories else []
    if scope == 'channels':
        ids = params.get('channel_ids') or []
        return list(rows.filter(pk__in=ids)) if ids else []
    return []


def parse_override_params(data):
    raw_date = str(data.get('date') or '').strip()
    try:
        day = datetime.date.fromisoformat(raw_date)
    except ValueError:
        raise ValidationError('请选择有效的重抓日期。') from None
    if not MIN_DATE <= day <= MAX_DATE:
        raise ValidationError('重抓日期需在 2000-01-01 至 2100-12-31 之间。')
    scope = str(data.get('scope') or 'all').strip()
    if scope not in SCOPES:
        raise ValidationError('频道范围无效，请刷新页面后重试。')
    params = {'date': day.isoformat(), 'scope': scope, 'force': True}
    if scope == 'categories':
        from .channel_categories import all_names
        categories = list(dict.fromkeys(
            str(value).strip() for value in _values(data, 'categories')
            if str(value).strip()
        ))
        if not categories:
            raise ValidationError('请选择至少一个分组。')
        if any(name not in set(all_names()) for name in categories):
            raise ValidationError('所选分组不存在，请刷新页面后重试。')
        if not resolve_channels({**params, 'categories': categories}):
            raise ValidationError('所选分组没有已启用且需要抓取节目的频道。')
        params['categories'] = categories
    elif scope == 'channels':
        from .models import Channel
        try:
            ids = list(dict.fromkeys(int(value) for value in _values(data, 'channel_ids')))
        except (TypeError, ValueError):
            raise ValidationError('频道选择无效，请刷新页面后重选。') from None
        if not ids:
            raise ValidationError('请选择至少一个频道。')
        if len(ids) > 2000:
            raise ValidationError('一次最多选择 2000 个频道。')
        found = set(Channel.objects.filter(
            pk__in=ids, ineed=1, has_epg=1
        ).values_list('pk', flat=True))
        if len(found) != len(ids):
            raise ValidationError('部分频道不存在、已停用或不抓取节目，请刷新页面后重选。')
        params['channel_ids'] = ids
    elif not resolve_channels(params):
        raise ValidationError('当前没有已启用且需要抓取节目的频道。')
    return params


def _date_value(value):
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            return None
    return value


def _run(task):
    from .channel_state import ChannelConfigurationChanged, require_current
    from .git_push import queue_after_export
    from .ingest import save_programmes
    from .models import Channel, CrawlFailure, Task
    from .observability import clean_reason
    from .options import options
    from .runtime_config import get_config
    from .source_concurrency import channel_job, run_jobs

    params = task.params or {}
    try:
        target_date = datetime.date.fromisoformat(params['date'])
    except (KeyError, TypeError, ValueError):
        raise ValueError('任务日期无效。') from None
    if not MIN_DATE <= target_date <= MAX_DATE:
        raise ValueError('任务日期超出允许范围。')
    channels = resolve_channels(params)
    if not channels:
        Task.objects.filter(pk=task.pk).update(
            status='failed', summary=f'覆盖重抓 {target_date} 未成功：没有符合条件的已启用频道。',
            details=[])
        return
    config = get_config()
    opts = options(config)
    run_date = timezone.localdate()
    output_dir = Path(os.getenv('EPG_DATA_DIR', '/data')) / 'tasks'
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshots = {channel.pk: channel for channel in channels}
    jobs, keys = [], []
    for channel in channels:
        env = os.environ.copy()
        # Prevent the daily-first-full-refresh helper from adding an
        # unrelated earliest-date constraint to an explicit override.
        env['EPG_CHANNEL_IDS'] = str(channel.pk)
        env['EPG_NO_PREVIOUS_CONTEXT'] = '1'
        output = output_dir / f'{task.pk}-override-{channel.pk}-{target_date.isoformat()}.json'
        jobs.append((
            channel.source or '', f'{channel.name} · {target_date}',
            channel_job(channel.pk, run_date, target_date, output,
                        config.task_timeout_seconds, env),
        ))
        keys.append(channel.pk)
    results, failures, skipped = [], [], []

    def complete(index, label, result, error, elapsed):
        channel = snapshots[keys[index]]
        try:
            require_current(channel)
            if not isinstance(result, dict):
                raise ValueError(error or '频道抓取进程未返回有效结果。')
            if result.get('ban') == 1:
                raise ValueError(result.get('msg') or '来源持续拒绝请求。')
            if result.get('worker_error'):
                raise ValueError(result.get('msg') or '频道抓取进程执行异常。')
            target_rows = [
                row for row in (result.get('epgs') or [])
                if _date_value(row.get('program_date')) == target_date
            ]
            if not target_rows:
                raise ValueError(result.get('msg') or f'没有返回 {target_date} 的节目。')
            payload = {**result, 'epgs': target_rows}
            if not isinstance(payload.get('last_program_date'), datetime.date):
                payload['last_program_date'] = target_date
            saved = save_programmes(channel, payload, date_range=(target_date, target_date))
            CrawlFailure.objects.filter(
                channel=channel, program_date=target_date
            ).update(resolved=True, next_retry=None)
            results.append({
                'override': True,
                'channel_id': channel.pk, 'name': channel.name,
                'date': target_date.isoformat(), 'status': 'success', 'saved': saved,
            })
            print(f'{label}：已覆盖 {saved} 条节目。', flush=True)
            if saved == 1:
                print(f'{label}：警告：当天仅覆盖 1 条节目，疑似来源只返回当前节目或单条兜底，请核对来源。', flush=True)
        except ChannelConfigurationChanged as exc:
            skipped.append({
                'override': True,
                'channel_id': channel.pk, 'name': channel.name,
                'date': target_date.isoformat(), 'status': 'skipped', 'error': str(exc),
            })
            print(f'{label}：{exc}', flush=True)
        except Exception as exc:
            reason = clean_reason(exc)
            failures.append({
                'override': True,
                'channel_id': channel.pk, 'name': channel.name,
                'date': target_date.isoformat(), 'status': 'failed', 'error': reason,
            })
            print(f'{label}：失败，保留旧数据：{reason}', flush=True)

    if jobs:
        Task.objects.filter(pk=task.pk).update(
            summary=f'正在覆盖重抓 {target_date}：{len(jobs)} 个频道')
        run_jobs(jobs, config.task_timeout_seconds, complete,
                 source_limit=opts['source_concurrency'])

    xml_error = ''
    push_task = None
    if results:
        try:
            from crawl.crawl import gen_test_m3u, gen_xml
            from utils.general import dirs, xmlinfo
            from .xml_output import compress_xml
            for sort in xmlinfo:
                _, filename = gen_xml(sort)
                compress_xml(filename)
            gen_test_m3u(Channel.get_need_channels(Channel, 'all')[0], dirs['testm3u_dir'])
        except Exception as exc:
            xml_error = clean_reason(exc)
            print(f'重新生成 XML 失败：{xml_error}', flush=True)
        else:
            push_task = queue_after_export(task)

    total = len(channels)
    if results:
        status = 'partial' if failures or skipped or xml_error else 'success'
        summary = f'覆盖重抓 {target_date}：成功 {len(results)}/{total} 个频道'
        if failures:
            summary += f'，失败 {len(failures)} 个（保留旧数据）'
        if skipped:
            summary += f'，配置变化跳过 {len(skipped)} 个'
        summary += '；已重新生成 XML' if not xml_error else f'；重新生成 XML 失败：{xml_error}'
        if push_task:
            summary += f'，Git 推送任务 #{push_task.pk} 已排队'
    else:
        status = 'failed'
        summary = f'覆盖重抓 {target_date} 未成功：成功 0/{total} 个频道'
        if failures:
            summary += f'，失败 {len(failures)} 个'
        if skipped:
            summary += f'，配置变化跳过 {len(skipped)} 个'
        summary += '；所有频道均保留旧数据。'
    Task.objects.filter(pk=task.pk).update(
        status=status, summary=summary, details=results + failures + skipped)


def run(task):
    from .models import Task
    from .observability import clean_reason
    try:
        _run(task)
    except Exception as exc:
        reason = clean_reason(exc)
        print(f'覆盖重抓失败：{reason}', flush=True)
        Task.objects.filter(pk=task.pk).update(
            status='failed', summary=f'覆盖重抓失败：{reason}')
