"""Batched status filters using stored real programme intervals."""
import datetime
from collections import defaultdict
from django.db.models import Exists, OuterRef, CharField, Q, Subquery
from django.db.models.functions import Cast
from django.utils import timezone
from .models import Epg

CHOICES = [('','全部状态'),('missing','当天无节目'),('incomplete','全天覆盖不完整'),('stale','更新过期')]


def filter_status(channels, status, today, opts):
    if status == 'missing':
        day_records = Epg.objects.filter(channel_id=Cast(OuterRef('pk'), CharField()), program_date=today)
        return channels.annotate(has_today=Exists(day_records)).filter(has_today=False)
    if status == 'stale':
        cutoff = timezone.now() - datetime.timedelta(hours=opts['public_stale_hours'])
        latest = Epg.objects.filter(channel_id=Cast(OuterRef('pk'), CharField())).order_by('-crawl_dt').values('crawl_dt')[:1]
        return channels.annotate(latest_ingestion=Subquery(latest)).filter(
            Q(latest_ingestion__lt=cutoff) | Q(latest_ingestion__isnull=True))
    if status != 'incomplete':
        return channels
    ids = {str(pk):pk for pk in channels.values_list('pk', flat=True)}
    start = timezone.make_aware(datetime.datetime.combine(today, datetime.time.min))
    end = start + datetime.timedelta(days=1)
    intervals = defaultdict(list)
    for pk, begin, stop in Epg.objects.filter(channel_id__in=ids, starttime__lt=end).filter(
            Q(endtime__gt=start) | Q(endtime__isnull=True, program_date=today)).exclude(
                title='精彩继续').values_list('channel_id','starttime','endtime'):
        if stop and end - datetime.timedelta(minutes=1) <= stop <= end:
            stop = end
        intervals[pk].append((max(begin,start), min(stop,end) if stop else max(begin,start)))
    tolerance = datetime.timedelta(minutes=opts['public_coverage_gap_minutes'])
    incomplete = []
    for pk in ids:
        cursor = start
        for begin, stop in sorted(intervals[pk]):
            if begin - cursor > tolerance:
                break
            cursor = max(cursor, stop)
        else:
            if end - cursor <= tolerance:
                continue
        incomplete.append(ids[pk])
    return channels.filter(pk__in=incomplete)
