"""Conservative daily empty-data evidence, independent of transport failures."""
import datetime
import re
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from .models import Channel, ChannelEmptyDay, Epg
from .options import options
from .db_retry import retry_sqlite_busy, write_transaction


def is_empty_result(result):
    if result.get('epgs') or result.get('ban'):
        return False
    if result.get('error_category') in ('network', 'config', 'program', 'data'):
        return False
    message = str(result.get('msg') or '')
    if re.search(r'超时|连接|网络|证书|认证|授权|token|密码|用户名|拒绝|失败|配置|解析|冲突|异常|无效|HTTP|timeout|refused|forbidden|unauthorized|ssl|dns', message, re.I):
        return False
    return bool(result.get('empty_confirmed') or re.search(
        r'暂无.{0,12}(?:有效)?节目|没有.{0,24}(?:有效)?节目|'
        r'节目列表为空|节目单为空|没有可用节目|未返回.{0,24}节目|'
        r'未提供.{0,24}节目|只提供(?:当天|今天|对应周)|不能查询|'
        r'对应周的节目|不提供未来|未来节目单|尚未发布|未发布|'
        r'空页面|空响应',
        message,
    ))


def is_future_unpublished_result(result):
    """Recognize a future placeholder schedule without retrying it."""
    if is_empty_result(result) or result.get('placeholder_schedule'):
        return True
    message = str(result.get('msg') or '')
    if result.get('error_category') in ('network', 'config', 'program', 'data'):
        return False
    if '节目名称全部相同' in message or '疑似异常节目单' in message:
        return True
    return bool(re.search(
        r'只提供(?:当天|今天|今日|本周|最近[^，。；]{0,12}(?:天|日))'
        r'|只提供[^，。；]{0,20}(?:当天|今天|今日)'
        r'|不支持[^，。；]{0,12}(?:历史|过去|未来)'
        r'|不提供[^，。；]{0,8}未来'
        r'|(?:尚未|暂未|未)(?:发布|更新|公布)'
        r'|只有[^，。；]{0,12}占位|占位节目'
        r'|超出(?:支持|可用)?范围'
        r'|HTTP\s*(?:404|410)\b',
        message,
        re.I,
    ))


@retry_sqlite_busy
def record(channel, day, result):
    if not options()['auto_disable_empty_channels'] or day != timezone.localdate():
        return
    with write_transaction():
        from .channel_state import is_current
        if not is_current(channel):return False
        ChannelEmptyDay.objects.update_or_create(channel_id=channel.pk, day=day,
            defaults={'confirmed_empty': bool(result.get('all_sources_empty'))})
    return True


def evaluate(today=None):
    if not options()['auto_disable_empty_channels']:
        return 0
    today = today or timezone.localdate()
    start = today - datetime.timedelta(days=5)
    ids = list(ChannelEmptyDay.objects.filter(day__gte=start, day__lt=today, confirmed_empty=True)
               .values('channel_id').annotate(days=Count('day')).filter(days=5).values_list('channel_id', flat=True))
    count = 0
    for pk in ids:
        with transaction.atomic():
            channel = Channel.objects.select_for_update().filter(pk=pk, ineed=1, has_epg=1).first()
            if channel is None or Epg.objects.filter(channel_id=str(pk), program_date__gte=start).exists():
                continue
            changed = Channel.objects.filter(pk=pk, has_epg=1).update(has_epg=0)
            if changed:
                from .models import Task
                Task.objects.create(kind='epg', status='success', finished_at=timezone.now(),
                    summary=f'{channel.name}（ID {pk}）连续 5 个完整自然日确认无节目，已自动将“是否有节目表”设为否。',
                    params={'auto_disabled_channel':pk, 'channel_ids':[pk]})
                ChannelEmptyDay.objects.filter(channel_id=pk).delete()
                count += 1
    ChannelEmptyDay.objects.filter(day__lt=today-datetime.timedelta(days=30)).delete()
    if count:
        from .tasks import enqueue
        enqueue('xml')
    return count
