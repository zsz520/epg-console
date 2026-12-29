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
    overlaps: int = 0
    largest_gap: float = 0


def daily_coverage(channel_ids, day):
    """Count the day's stored starts. Real cross-midnight intervals count for coverage."""
    ids = {str(pk): pk for pk in channel_ids}
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    stop = start + datetime.timedelta(days=1)
    rows = real_programmes().filter(channel_id__in=ids, starttime__lt=stop).filter(
        Q(endtime__gt=start) | Q(program_date=day))
    intervals = defaultdict(list)
    for pk, begin, end, date in rows.values_list(
            'channel_id', 'starttime', 'endtime', 'program_date').iterator(chunk_size=2000):
        intervals[pk].append((begin, end, date))
    for pk, key in ids.items():
        coverage = DailyCoverage()
        cursor = start
        channel_rows = sorted(intervals[pk], key=lambda row: row[0])
        for index, (begin, end, date) in enumerate(channel_rows):
            if date == day:
                coverage.starts += 1
            if end is None:
                coverage.invalid += 1
                # Public projection treats a missing final end as day end and
                # infers an intermediate end from the next start. Do the same
                # here so invalid_time is not counted again as a false gap.
                next_begin = (
                    channel_rows[index + 1][0]
                    if index + 1 < len(channel_rows) else stop
                )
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
