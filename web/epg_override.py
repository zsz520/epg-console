"""Force re-fetch selected dates/channels and replace each date only on success."""
import datetime
import os
from pathlib import Path

from django.core.exceptions import ValidationError
from django.utils import timezone

MIN_DATE = datetime.date(2000, 1, 1)
MAX_DATE = datetime.date(2100, 12, 31)
MAX_RANGE_DAYS = 31
MAX_JOBS = 5000
SCOPES = ('all', 'categories', 'sources', 'problems', 'channels')
PROBLEMS = ('missing', 'sparse', 'incomplete', 'failed', 'stale')
PROBLEM_LABELS = {
    'missing': '当天无节目',
    'sparse': '节目过少',
    'incomplete': '覆盖不完整',
    'failed': '有未解决失败记录',
    'stale': '抓取已过期',
}


def _values(data, key):
    if hasattr(data, 'getlist'):
        return data.getlist(key)
    value = data.get(key, [])
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value] if value not in (None, '') else []


def _date_list(raw_start, raw_end=None):
    try:
        start = datetime.date.fromisoformat(str(raw_start or '').strip())
    except ValueError:
        raise ValueError('请选择有效的重抓日期。') from None
    raw_end = str(raw_end or '').strip()
    if raw_end:
        try:
            end = datetime.date.fromisoformat(raw_end)
        except ValueError:
            raise ValueError('请选择有效的结束日期。') from None
    else:
        end = start
    if not MIN_DATE <= start <= MAX_DATE or not MIN_DATE <= end <= MAX_DATE:
        raise ValueError('重抓日期需在 2000-01-01 至 2100-12-31 之间。')
    if end < start:
        raise ValueError('结束日期不能早于开始日期。')
    days = (end - start).days + 1
    if days > MAX_RANGE_DAYS:
        raise ValueError(f'一次最多选择 {MAX_RANGE_DAYS} 天。')
    return [start + datetime.timedelta(days=offset) for offset in range(days)]


def _problem_channel_ids(rows, day, problems):
    from django.db.models import Count, Q
    from .models import CrawlFailure
    from .options import options
    from .public_status import daily_coverage, real_programmes

    selected = set(problems)
    channel_ids = list(rows.values_list('pk', flat=True))
    ids = set()
    if selected & {'missing', 'sparse'}:
        counts = {
            str(row['channel_id']): row['total']
            for row in real_programmes().filter(program_date=day)
            .values('channel_id').annotate(total=Count('pk'))
        }
        if 'missing' in selected:
            ids.update(pk for pk in channel_ids if counts.get(str(pk), 0) == 0)
        if 'sparse' in selected:
            limit = max(1, int(options()['notification_sparse_programme_max'] or 1))
            ids.update(pk for pk in channel_ids if 1 <= counts.get(str(pk), 0) <= limit)
    if 'incomplete' in selected:
        tolerance = options()['public_coverage_gap_minutes'] * 60
        for pk, coverage in daily_coverage(channel_ids, day):
            if coverage.largest_gap > tolerance or coverage.invalid or coverage.overlaps:
                ids.add(pk)
    if 'failed' in selected:
        ids.update(CrawlFailure.objects.filter(
            channel_id__in=channel_ids, program_date=day, resolved=False
        ).values_list('channel_id', flat=True))
    if 'stale' in selected:
        cutoff = timezone.now() - datetime.timedelta(hours=options()['public_stale_hours'])
        ids.update(rows.filter(
            Q(last_crawl_dt__lt=cutoff) | Q(last_crawl_dt__isnull=True)
        ).values_list('pk', flat=True))
    return ids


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
    if scope == 'sources':
        sources = params.get('sources') or []
        return list(rows.filter(source__in=sources)) if sources else []
    if scope == 'problems':
        problems = params.get('problems') or []
        if not problems:
            return []
        try:
            day = datetime.date.fromisoformat(str(params.get('date') or timezone.localdate().isoformat()))
        except ValueError:
            day = timezone.localdate()
        ids = _problem_channel_ids(rows, day, problems)
        return list(rows.filter(pk__in=ids)) if ids else []
    if scope == 'channels':
        ids = params.get('channel_ids') or []
        return list(rows.filter(pk__in=ids)) if ids else []
    return []


def parse_override_params(data):
    try:
        dates = _date_list(data.get('date'), data.get('end_date'))
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    scope = str(data.get('scope') or 'all').strip()
    if scope not in SCOPES:
        raise ValidationError('频道范围无效，请刷新页面后重试。')
    params = {'date': dates[0].isoformat(), 'scope': scope, 'force': True}
    if len(dates) > 1:
        params['end_date'] = dates[-1].isoformat()
    channels = []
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
        channels = resolve_channels({**params, 'categories': categories})
        if not channels:
            raise ValidationError('所选分组没有已启用且需要抓取节目的频道。')
        params['categories'] = categories
    elif scope == 'sources':
        raw_sources = _values(data, 'override_sources') or _values(data, 'sources')
        sources = list(dict.fromkeys(
            str(value).strip() for value in raw_sources
            if str(value).strip()
        ))
        if not sources:
            raise ValidationError('请选择至少一个来源。')
        available = {channel.source for channel in resolve_channels({'scope': 'all'}) if channel.source}
        if any(source not in available for source in sources):
            raise ValidationError('所选来源没有已启用且需要抓取节目的频道，请刷新页面后重选。')
        channels = resolve_channels({**params, 'sources': sources})
        params['sources'] = sources
    elif scope == 'problems':
        problems = list(dict.fromkeys(
            str(value).strip() for value in _values(data, 'problems')
            if str(value).strip()
        ))
        if not problems:
            raise ValidationError('请选择至少一种异常类型。')
        if any(problem not in PROBLEMS for problem in problems):
            raise ValidationError('异常类型无效，请刷新页面后重试。')
        params['problems'] = problems
        matches = [len(resolve_channels({**params, 'date': day.isoformat()})) for day in dates]
        if not any(matches):
            raise ValidationError('所选日期没有符合异常条件的启用频道。')
        if sum(matches) > MAX_JOBS:
            raise ValidationError(f'一次最多覆盖重抓 {MAX_JOBS} 个频道日期，请缩小范围或日期。')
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
        channels = resolve_channels(params)
    else:
        channels = resolve_channels(params)
        if not channels:
            raise ValidationError('当前没有已启用且需要抓取节目的频道。')
    if scope != 'problems' and len(channels) * len(dates) > MAX_JOBS:
        raise ValidationError(f'一次最多覆盖重抓 {MAX_JOBS} 个频道日期，请缩小范围或日期。')
    return params


def preview_override(params):
    dates = _date_list(params.get('date'), params.get('end_date'))
    if params.get('scope') == 'problems':
        channel_ids, jobs = set(), 0
        for day in dates:
            matched = resolve_channels({**params, 'date': day.isoformat()})
            jobs += len(matched)
            channel_ids.update(channel.pk for channel in matched)
        return {'channels': len(channel_ids), 'jobs': jobs, 'dates': len(dates)}
    channels = resolve_channels(params)
    return {'channels': len(channels), 'jobs': len(channels) * len(dates), 'dates': len(dates)}


def _date_value(value):
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            return None
    return value


def _run(task):
    from .channel_state import (
        ChannelConfigurationChanged, is_current, require_current,
    )
    from .git_push import queue_after_export
    from .ingest import save_programmes
    from .models import Channel, CrawlFailure, Task
    from .observability import clean_reason
    from .options import options
    from .runtime_config import get_config
    from .source_concurrency import (
        channel_job, retryable_epg_result, run_jobs,
    )

    params = task.params or {}
    try:
        dates = _date_list(params.get('date'), params.get('end_date'))
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    date_label = dates[0].isoformat() if len(dates) == 1 else f'{dates[0].isoformat()} ~ {dates[-1].isoformat()}'
    unit = '个频道' if len(dates) == 1 else '个频道日期'
    config = get_config()
    opts = options(config)
    run_date = timezone.localdate()
    output_dir = Path(os.getenv('EPG_DATA_DIR', '/data')) / 'tasks'
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshots = {}
    jobs, keys = [], []
    for target_date in dates:
        channels = resolve_channels({**params, 'date': target_date.isoformat()})
        for channel in channels:
            snapshots[channel.pk] = channel
            env = os.environ.copy()
            # Prevent the daily-first-full-refresh helper from adding an
            # unrelated earliest-date constraint to an explicit override.
            env['EPG_CHANNEL_IDS'] = str(channel.pk)
            env['EPG_NO_PREVIOUS_CONTEXT'] = '1'
            env['EPG_ROUND_RETRY'] = '1'
            output = output_dir / f'{task.pk}-override-{channel.pk}-{target_date.isoformat()}.json'
            jobs.append((
                channel.source or '', f'{channel.name} · {target_date}',
                channel_job(channel.pk, run_date, target_date, output,
                            config.task_timeout_seconds, env, round_retry=True),
            ))
            keys.append((channel.pk, target_date))
    if not jobs:
        Task.objects.filter(pk=task.pk).update(
            status='failed', summary=f'覆盖重抓 {date_label} 未成功：没有符合条件的已启用频道。',
            details=[])
        return
    results, failures, skipped = [], [], []

    def complete(index, label, result, error, elapsed):
        channel_pk, target_date = keys[index]
        channel = snapshots[channel_pk]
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

    def should_retry_override(index, label, result, error):
        if index >= len(keys):
            return False
        channel_pk, target_date = keys[index]
        channel = snapshots.get(channel_pk)
        if channel is None:
            return False
        try:
            if not is_current(channel):
                return False
        except Exception:
            return False
        return retryable_epg_result(
            result, error, target_date=target_date, run_date=run_date,
        )

    if jobs:
        Task.objects.filter(pk=task.pk).update(
            summary=f'正在覆盖重抓 {date_label}：{len(jobs)} 个{unit}')
        run_jobs(
            jobs, config.task_timeout_seconds, complete,
            source_limit=opts['source_concurrency'],
            retry_rounds=opts['retries'],
            retry_delay_seconds=opts['retry_delay_seconds'],
            should_retry=should_retry_override,
        )

    xml_error = ''
    push_task = None
    if results:
        try:
            from crawl.crawl import gen_test_m3u, gen_xml
            from utils.general import dirs, xmlinfo
            from .xml_output import compress_xml, export_lock
            with export_lock(dirs['share']):
                for sort in xmlinfo:
                    _, filename = gen_xml(sort)
                    compress_xml(filename)
                gen_test_m3u(
                    Channel.get_need_channels(Channel, 'all')[0],
                    dirs['testm3u_dir'],
                )
        except Exception as exc:
            xml_error = clean_reason(exc)
            print(f'重新生成 XML 失败：{xml_error}', flush=True)
        else:
            push_task = queue_after_export(task)

    total = len(jobs)
    if results:
        status = 'partial' if failures or skipped or xml_error else 'success'
        summary = f'覆盖重抓 {date_label}：成功 {len(results)}/{total} {unit}'
        if failures:
            summary += f'，失败 {len(failures)} 个（保留旧数据）'
        if skipped:
            summary += f'，配置变化跳过 {len(skipped)} 个'
        summary += '；已重新生成 XML' if not xml_error else f'；重新生成 XML 失败：{xml_error}'
        if push_task:
            summary += f'，Git 推送任务 #{push_task.pk} 已排队'
    else:
        status = 'failed'
        summary = f'覆盖重抓 {date_label} 未成功：成功 0/{total} {unit}'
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
