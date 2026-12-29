"""Persistent alert transitions and a retrying JSON Webhook outbox."""
import datetime
from collections import Counter
import uuid
import time

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .db_retry import write_transaction
from .models import AlertState, AlertEvent, Channel, SourceHealth, Task
from .public_status import real_programmes, sparse_programmes
from .observability import clean_reason
from .options import options

_last_check = 0


def tick(now=None):
    global _last_check
    if time.monotonic()-_last_check<60:return
    evaluate(now)
    _last_check=time.monotonic()


def transition(key, active, message, opts, now):
    with write_transaction():
        if active:
            state, _ = AlertState.objects.get_or_create(key=key)
        else:
            state = AlertState.objects.filter(key=key, active=True).first()
            if not state:
                return
        message=clean_reason(message)
        phase=None
        if active and not state.active:
            state.events.filter(status='pending').update(status='cancelled')
            state.cycle += 1
            state.sequence = 0
            phase = 'opened'
        elif active and state.active:
            minutes=opts['notification_reminder_minutes']
            if minutes and state.last_event_at and now-state.last_event_at>=datetime.timedelta(minutes=minutes):
                state.sequence+=1;phase='reminder'
        elif not active and state.active:
            AlertEvent.objects.filter(state=state,status='pending').update(status='cancelled')
            if opts['notification_recovery'] and state.events.filter(
                    unique_key__startswith=f'{key}:{state.cycle}:',status='sent').exists():phase='recovered'
        if not phase and state.active == active and state.message == message:
            return
        state.active=active;state.message=message
        if phase:
            sequence=0 if phase=='recovered' else state.sequence
            AlertEvent.objects.get_or_create(unique_key=f'{key}:{state.cycle}:{phase}:{sequence}',defaults={
                'state':state,'phase':phase,'message':message,'created_at':now,'next_attempt':now})
            state.last_event_at=now
        state.save()


def rule_enabled(key, opts):
    if key == 'test':
        return True
    if not opts['notification_enabled']:
        return False
    if key == 'backup':
        return opts['notification_backup_failed']
    if key == 'missing-programmes':
        return bool(opts['notification_missing_count'] or opts['notification_missing_percent'])
    if key == 'sparse-programmes':
        return bool(opts['notification_sparse_programme_max'])
    return True


def clear_rules(states):
    """Disabling a check cancels queued alerts, it is not a recovery."""
    with write_transaction():
        AlertEvent.objects.filter(state__in=states, status='pending').update(status='cancelled')
        states.filter(active=True).update(active=False)


def evaluate(now=None):
    now=now or timezone.now();opts=options()
    stuck=AlertEvent.objects.filter(status='sending',next_attempt__lt=now-datetime.timedelta(minutes=2))
    stuck.filter(attempts__gte=3).update(status='failed',error='发送任务中断，已达到最多尝试次数')
    stuck.filter(attempts__lt=3).update(status='pending',error='发送任务中断，将重试')
    if not opts['notification_enabled']:
        clear_rules(AlertState.objects.exclude(key='test'))
        if AlertEvent.objects.filter(phase='test',status='pending',next_attempt__lte=now).exists():
            from .tasks import enqueue
            enqueue('notify',params={'notification_outbox':True})
        return
    disabled = [key for key in ('backup', 'missing-programmes', 'sparse-programmes')
                if not rule_enabled(key, opts)]
    if disabled:
        clear_rules(AlertState.objects.filter(key__in=disabled))
    if not opts['notification_recovery']:
        AlertEvent.objects.filter(status='pending',phase='recovered').update(status='cancelled')
    if not opts['notification_reminder_minutes']:
        AlertEvent.objects.filter(status='pending',phase='reminder').update(status='cancelled')
    for health in SourceHealth.objects.filter(checked_at__gte=now-datetime.timedelta(days=1)):
        active=not health.success and health.consecutive_failures>=opts['notification_source_failures']
        key=f'source:{health.source_id}:{health.kind}'
        message=(f'来源 {health.source_id}（{health.get_kind_display()}）连续失败 {health.consecutive_failures} 次：{health.reason}'
                 if active else f'来源 {health.source_id}（{health.get_kind_display()}）已恢复或未达到告警阈值。')
        transition(key,active,message,opts,now)
    local=timezone.localtime(now)
    if rule_enabled('missing-programmes', opts) and local.strftime('%H:%M') >= opts['notification_missing_after']:
        channels=Channel.objects.filter(ineed=1,has_epg=1)
        total=channels.count()
        covered=real_programmes().filter(channel_id__in=[str(pk) for pk in channels.values_list('pk', flat=True)],
                                         program_date=local.date()).values('channel_id').distinct().count()
        missing=max(0,total-covered);percent=missing*100/total if total else 0
        active=bool(total and ((opts['notification_missing_count'] and missing>=opts['notification_missing_count']) or
                             (opts['notification_missing_percent'] and percent>=opts['notification_missing_percent'])))
        transition('missing-programmes',active,f'{local.date()} 当天无真实节目频道 {missing}/{total}（{percent:.1f}%）。',opts,now)
    if rule_enabled('sparse-programmes', opts) and local.strftime('%H:%M') >= opts['notification_missing_after']:
        limit = int(opts['notification_sparse_programme_max'] or 1)
        sparse = sparse_programmes(local.date(), limit)
        names = [item['channel'].name for item in sparse]
        sample = '、'.join(names[:10])
        if len(names) > 10:
            sample += f' 等 {len(names)} 个'
        message = (
            f'{local.date()} 当天有 {len(sparse)} 个频道节目过少（不超过 {limit} 条）：{sample}。'
            if sparse else f'{local.date()} 当天没有节目过少的启用频道。'
        )
        transition('sparse-programmes', bool(sparse), message, opts, now)
    if opts['notification_backup_failed']:
        backup=Task.objects.filter(kind='backup',status__in=['success','failed','partial']).order_by('-pk').first()
        if backup:transition('backup',backup.status!='success',
                             f'完整备份任务 #{backup.pk}：'+('已恢复成功。' if backup.status=='success' else clean_reason(backup.summary)),opts,now)
    if AlertEvent.objects.filter(status='pending',next_attempt__lte=now).exists():
        from .tasks import enqueue
        enqueue('notify',params={'notification_outbox':True})


def queue_test(user, *, actor=''):
    opts=options()
    if not opts['notification_webhook_url']:raise ValidationError('请先在设置中心保存 Webhook 地址。')
    with write_transaction():
        if AlertEvent.objects.filter(phase='test',created_at__gte=timezone.now()-datetime.timedelta(minutes=1)).exists():
            raise ValidationError('每分钟最多提交一次测试通知。')
        state,_=AlertState.objects.get_or_create(key='test')
        submitter = user.get_username() if user is not None else (actor or 'AI 管理 API')
        event=AlertEvent.objects.create(state=state,unique_key='test:'+uuid.uuid4().hex,phase='test',
                                        message=f'EPG 控制台测试通知，由 {submitter} 提交。')
        from .tasks import enqueue
        transaction.on_commit(lambda:enqueue('notify',user=user,params={'notification_outbox':True}),robust=True)
    return event


def deliver(event, opts=None, now=None):
    """No URL, response body or exception string is persisted or printed."""
    import requests
    opts=opts or options();now=now or timezone.now()
    state=AlertState.objects.get(pk=event.state_id)
    if event.phase != 'test' and (
            not rule_enabled(state.key, opts)
            or not event.unique_key.startswith(f'{state.key}:{state.cycle}:')
            or (event.phase == 'recovered' and (state.active or not opts['notification_recovery']))
            or (event.phase == 'reminder' and not opts['notification_reminder_minutes'])
            or (event.phase in ('opened', 'reminder') and not state.active)):
        AlertEvent.objects.filter(pk=event.pk, status='pending').update(status='cancelled')
        return
    from django.db.models import F
    if not AlertEvent.objects.filter(pk=event.pk,status='pending').update(
            status='sending',attempts=F('attempts')+1,next_attempt=now):
        return
    event.refresh_from_db()
    error='';success=False
    try:
        target=opts['notification_webhook_url']
        if not target:raise ValueError
        from .url_policy import validate_fetch_url
        validate_fetch_url(target)
        with requests.post(target,json={'event_id':event.unique_key,'event':event.phase,
                            'key':event.state.key,'message':event.message,'site':opts['site_name'],
                            'created_at':event.created_at.isoformat()},timeout=(2,4),allow_redirects=False,stream=True) as response:
            success=200<=response.status_code<300
            if not success:error=f'HTTP {response.status_code}'
    except requests.Timeout:error='连接或响应超时'
    except requests.ConnectionError:error='连接失败'
    except (requests.RequestException,ValueError):error='Webhook 地址无效或请求失败'
    attempts=event.attempts
    updated = AlertEvent.objects.filter(pk=event.pk, status='sending', attempts=attempts).update(
        status='sent' if success else ('failed' if attempts>=3 else 'pending'),
        attempts=attempts,error=error,delivered_at=now if success else None,
        next_attempt=now+datetime.timedelta(seconds=30*2**(attempts-1)))
    if not updated or not success or event.phase not in ('opened', 'reminder'):
        return
    state.refresh_from_db()
    current = options()
    if (not state.active and current['notification_recovery'] and rule_enabled(state.key, current)
            and event.unique_key.startswith(f'{state.key}:{state.cycle}:')):
        # The condition can clear while an HTTP request is in flight.
        AlertEvent.objects.get_or_create(unique_key=event.unique_key.rsplit(':',2)[0]+':recovered:0',defaults={
            'state':state,'phase':'recovered','message':state.message,'next_attempt':now})


def run(task):
    # A task killed in transit may be retried. event_id lets receivers deduplicate.
    events=list(AlertEvent.objects.select_related('state').filter(status='pending',next_attempt__lte=timezone.now()).order_by('pk')[:5])
    for event in events: deliver(event)
    counts = Counter(AlertEvent.objects.filter(pk__in=[event.pk for event in events]).values_list('status', flat=True))
    status = 'success'
    if counts['failed'] or counts['pending']:
        status = 'partial' if counts['sent'] or counts['pending'] else 'failed'
    Task.objects.filter(pk=task.pk).update(
        status=status, summary=f"已发送 {counts['sent']} 条，待重试 {counts['pending']} 条，"
                               f"失败 {counts['failed']} 条，已取消 {counts['cancelled']} 条。")
