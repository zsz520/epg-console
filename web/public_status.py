"""Real programme counts and daily coverage shared by the website and diagnostics."""
import datetime
from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Count, Exists, OuterRef, CharField, Q, Subquery
from django.db.models.functions import Cast
from django.utils import timezone

from .models import Channel, Epg

CHOICES = [('', '全部状态'), ('missing', '当天无节目'), ('incomplete', '全天覆盖不完整'), ('stale', '更新过期')]


def real_programmes():
    # Some older snapshots contain placeholders as actual rows.
    return Epg.objects.exclude(title__in=['', '精彩继续'])


def programme_counts(day):
    """Real programme counts keyed by channel ID string for one day."""
    return {
        str(row['channel_id']): row['total']
        for row in real_programmes().filter(program_date=day)
        .values('channel_id').annotate(total=Count('pk'))
    }


def sparse_programmes(day, max_count=1):
    """Enabled channels with a small, non-zero number of real programmes on day.

    A source fallback that returns only the current programme should be treated
    as a data-quality warning, not as a complete day schedule. Channels with
    zero programmes are reported separately as missing.
    """
    try:
        max_count = int(max_count)
    except (TypeError, ValueError):
        max_count = 1
    if max_count < 1:
        return []
    counts = programme_counts(day)
    counts = {
        key: total for key, total in counts.items()
        if 1 <= total <= max_count
    }
    if not counts:
        return []
    channels = Channel.objects.filter(ineed=1, has_epg=1)
    rows = []
    for channel in channels.order_by('name', 'pk'):
        total = counts.get(str(channel.pk))
        if total is not None:
            rows.append({'channel': channel, 'count': total})
    return rows


@dataclass
class DailyCoverage:
    starts: int = 0
    invalid: int = 0
    output_invalid: int = 0
    overlaps: int = 0
    output_overlaps: int = 0
    cross_midnight: int = 0
    largest_gap: float = 0


def _output_quality_counts(records, day, channel_id, config, opts):
    """Count overlaps and invalid intervals left in public output."""
    from .programmes import project
    if not records:
        return 0, 0
    projected = project(
        records,
        split=config.split_midnight,
        fill=config.fill_programme_gaps,
        midnight_fill=bool(opts.get('fill_midnight_start', True)),
        gap_title=str(opts.get('gap_filler_title') or '').strip() or '精彩继续',
        midnight_title=str(opts.get('midnight_start_title') or '').strip() or '开始',
        date=day,
        channel_ids=[channel_id],
    )
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    stop = start + datetime.timedelta(days=1)
    cursor = start
    overlaps = 0
    invalid = 0
    for row in projected:
        begin = row.get('starttime')
        end = row.get('endtime')
        if end is None:
            invalid += 1
            continue
        if not isinstance(begin, datetime.datetime) or not isinstance(end, datetime.datetime):
            continue
        if end <= begin:
            invalid += 1
            continue
        begin, end = max(begin, start), min(end, stop)
        if end <= begin:
            continue
        if begin < cursor - datetime.timedelta(seconds=1):
            overlaps += 1
        cursor = max(cursor, end)
    return overlaps, invalid


def daily_coverage(channel_ids, day, *, check_output=False):
    """Count the day's stored starts. Real cross-midnight intervals count for coverage."""
    ids = {str(pk): pk for pk in channel_ids}
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    stop = start + datetime.timedelta(days=1)
    rows = real_programmes().filter(channel_id__in=ids, starttime__lt=stop).filter(
        Q(endtime__gt=start) | Q(program_date=day))
    if check_output:
        from .options import options
        from .runtime_config import get_config
        config = get_config()
        opts = options(config)
        field_names = [
            'channel_id', 'starttime', 'endtime', 'program_date',
            'title', 'descr', 'source', 'end_inferred',
        ]
    else:
        config = opts = None
        field_names = ['channel_id', 'starttime', 'endtime', 'program_date']
    intervals = defaultdict(list)
    for values in rows.values_list(*field_names).iterator(chunk_size=2000):
        pk, begin, end, date = values[:4]
        if check_output:
            title, descr, source, end_inferred = values[4:]
            intervals[pk].append({
                'channel_id': pk,
                'starttime': begin,
                'endtime': end,
                'program_date': date,
                'title': title,
                'descr': descr,
                'source': source,
                'inferred_end': end_inferred,
            })
        else:
            intervals[pk].append((begin, end, date))
    for pk, key in ids.items():
        coverage = DailyCoverage()
        cursor = start
        channel_rows = sorted(
            intervals[pk],
            key=lambda row: row['starttime'] if check_output else row[0],
        )
        for index, item in enumerate(channel_rows):
            if check_output:
                begin = item['starttime']
                end = item['endtime']
                date = item['program_date']
            else:
                begin, end, date = item
            if date == day:
                coverage.starts += 1
            if check_output and end is not None and end > begin:
                local_begin = timezone.localtime(begin)
                local_end = timezone.localtime(end)
                next_midnight = timezone.make_aware(datetime.datetime.combine(
                    local_begin.date() + datetime.timedelta(days=1),
                    datetime.time.min,
                ))
                if local_end > next_midnight:
                    coverage.cross_midnight += 1
            if end is None:
                coverage.invalid += 1
                # Public projection treats a missing final end as day end and
                # infers an intermediate end from the next start. Do the same
                # here so invalid_time is not counted again as a false gap.
                if index + 1 < len(channel_rows):
                    next_row = channel_rows[index + 1]
                    next_begin = (
                        next_row['starttime'] if check_output else next_row[0]
                    )
                else:
                    next_begin = stop
                end = min(next_begin, stop)
            elif end <= begin:
                coverage.invalid += 1
                continue
            begin, end = max(begin, start), min(end, stop)
            if end <= begin:
                continue
            if end >= stop - datetime.timedelta(minutes=1):
                end = stop
            gap = (begin - cursor).total_seconds()
            if gap < -1:
                coverage.overlaps += 1
            coverage.largest_gap = max(coverage.largest_gap, gap)
            cursor = max(cursor, end)
        coverage.largest_gap = max(coverage.largest_gap, (stop - cursor).total_seconds())
        if check_output and (coverage.overlaps or coverage.invalid):
            coverage.output_overlaps, coverage.output_invalid = _output_quality_counts(
                channel_rows, day, key, config, opts,
            )
        yield key, coverage


def filter_status(channels, status, today, opts):
    if status == 'missing':
        day_records = real_programmes().filter(channel_id=Cast(OuterRef('pk'), CharField()), program_date=today)
        return channels.annotate(has_today=Exists(day_records)).filter(has_today=False)
    if status == 'stale':
        cutoff = timezone.now() - datetime.timedelta(hours=opts['public_stale_hours'])
        latest = real_programmes().filter(channel_id=Cast(OuterRef('pk'), CharField())).order_by('-crawl_dt').values('crawl_dt')[:1]
        return channels.annotate(latest_ingestion=Subquery(latest)).filter(
            Q(latest_ingestion__lt=cutoff) | Q(latest_ingestion__isnull=True))
    if status == 'incomplete':
        tolerance = opts['public_coverage_gap_minutes'] * 60
        coverage = daily_coverage(channels.values_list('pk', flat=True), today)
        return channels.filter(pk__in=[pk for pk, result in coverage if result.largest_gap > tolerance])
    return channels
