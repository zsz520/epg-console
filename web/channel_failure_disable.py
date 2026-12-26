"""Conservative automatic disabling after repeated channel crawl failures."""
import datetime
import logging

from django.db import transaction
from django.db import DatabaseError
from django.db.models import Count, F
from django.db.models.functions import Greatest
from django.utils import timezone

from .db_retry import retry_sqlite_busy, write_transaction
from .models import Channel, ChannelFailureDay, Task
from .options import options

logger = logging.getLogger(__name__)


@retry_sqlite_busy
def record(channel, success, when=None):
    """Record one completed channel crawl attempt for a natural day."""
    if not options()['auto_disable_failed_channels']:
        return False
    now = when or timezone.now()
    day = timezone.localdate(now)
    with write_transaction():
        from .channel_state import is_current
        if not is_current(channel):
            return False
        row, _ = ChannelFailureDay.objects.get_or_create(channel=channel, day=day)
        if success:
            ChannelFailureDay.objects.filter(pk=row.pk).update(
                consecutive_failures=0,
                attempts=F('attempts') + 1,
            )
        else:
            ChannelFailureDay.objects.filter(pk=row.pk).update(
                consecutive_failures=F('consecutive_failures') + 1,
                max_consecutive_failures=Greatest(
                    F('max_consecutive_failures'),
                    F('consecutive_failures') + 1,
                ),
                attempts=F('attempts') + 1,
            )
    return True


def record_outcomes(outcomes, when=None):
    """Record one outcome per channel; a partial success resets the streak."""
    if not options()['auto_disable_failed_channels']:
        return 0
    merged = {}
    for channel, success in outcomes:
        state = merged.setdefault(channel.pk, [channel, False])
        state[1] = bool(state[1] or success)
    recorded = 0
    for channel, success in merged.values():
        try:
            if record(channel, success, when):
                recorded += 1
        except DatabaseError:
            logger.debug('频道连续失败证据暂不可写入。')
    if recorded:
        try:
            evaluate(today=timezone.localdate(when or timezone.now()))
        except DatabaseError:
            logger.debug('频道自动停用检查暂不可执行。')
    return recorded


@retry_sqlite_busy
def evaluate(today=None):
    opts = options()
    if not opts['auto_disable_failed_channels']:
        return 0
    today = today or timezone.localdate()
    days = max(1, int(opts['auto_disable_failure_days']))
    per_day = max(1, int(opts['auto_disable_failure_count']))
    start = today - datetime.timedelta(days=days - 1)
    ids = list(
        ChannelFailureDay.objects.filter(
            day__gte=start,
            day__lte=today,
            consecutive_failures__gte=per_day,
        )
        .values('channel_id')
        .annotate(qualified_days=Count('day'))
        .filter(qualified_days=days)
        .values_list('channel_id', flat=True)
    )
    count = 0
    for pk in ids:
        with transaction.atomic():
            channel = Channel.objects.select_for_update().filter(
                pk=pk, ineed=1, has_epg=1,
            ).first()
            if channel is None:
                continue
            changed = Channel.objects.filter(pk=pk, has_epg=1).update(has_epg=0)
            if not changed:
                continue
            Task.objects.create(
                kind='epg',
                status='success',
                finished_at=timezone.now(),
                summary=(
                    f'{channel.name}（ID {pk}）连续 {days} 个自然日、'
                    f'每日至少连续 {per_day} 次抓取失败，'
                    '已自动将“是否有节目表”设为否。'
                ),
                params={
                    'auto_disabled_channel': pk,
                    'auto_disable_reason': 'crawl_failure',
                    'channel_ids': [pk],
                },
            )
            ChannelFailureDay.objects.filter(channel_id=pk).delete()
            count += 1
    ChannelFailureDay.objects.filter(
        day__lt=today - datetime.timedelta(days=max(30, days + 5))
    ).delete()
    if count:
        from .tasks import enqueue
        enqueue('xml')
    return count
