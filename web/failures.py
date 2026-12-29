import datetime
from django.utils import timezone
from .models import CrawlFailure,Task
from .db_retry import retry_sqlite_busy, write_transaction


def _local_day_start(day):
    return timezone.make_aware(
        datetime.datetime.combine(day, datetime.time.min),
        timezone.get_current_timezone(),
    )


@retry_sqlite_busy
def failed(channel,day,reason):
    from .options import options
    from .observability import clean_reason
    reason=clean_reason(reason)
    now=timezone.now()
    future=day>timezone.localdate(now)
    with write_transaction():
        from .channel_state import is_current
        if not is_current(channel):return False
        row,_=CrawlFailure.objects.get_or_create(channel=channel,program_date=day)
        if row.resolved:row.auto_attempts=0;row.attempts=0
        row.resolved=False;row.attempts+=1;row.reason=reason
        if future:
            row.auto_attempts=0
            row.next_retry=None
        else:
            row.next_retry=now+datetime.timedelta(minutes=options()['failure_retry_minutes'])
        row.save()
    return True


def eligible(now=None, *, include_future=True):
    from .options import options
    now=now or timezone.now()
    today=timezone.localdate(now)
    rows = CrawlFailure.objects.filter(
        resolved=False, channel__ineed=1, channel__has_epg=1,
    )
    if include_future:
        rows = rows.filter(
            program_date__gte=today,
            program_date__lt=today + datetime.timedelta(days=options()['crawl_days'])
        )
    else:
        # Failures first observed before their programme date were merely
        # unpublished placeholders. Do not retry them until a same-day crawl
        # records a fresh failure.
        rows = rows.filter(
            program_date=today,
            last_failed__gte=_local_day_start(today),
        )
    return rows


def priority_crawl_pending(exclude_pk=None):
    from .tasks import higher_priority_crawl_pending
    return higher_priority_crawl_pending(exclude_pk=exclude_pk)


def full_epg_pending():
    """Keep the old name for callers; scheduled and manual crawl work all win."""
    return priority_crawl_pending()


def queue_due(now=None):
    from .options import options
    from .tasks import enqueue
    now=now or timezone.now();opts=options()
    if not opts['auto_retry_failures'] or Task.objects.filter(kind='retry',status__in=['queued','running']).exists():return
    if priority_crawl_pending():
        return
    ids=list(eligible(now, include_future=False).filter(
        next_retry__lte=now,
        auto_attempts__lt=opts['failure_retry_rounds'],
    ).order_by('next_retry','pk').values_list('pk',flat=True)[:opts['failure_retry_batch_size']])
    if ids:enqueue('retry',params={'failure_ids':ids,'automatic':True})


def run(task):
    from crawl.crawl import get_epg,gen_xml
    from .ingest import save_programmes
    from utils.general import xmlinfo
    from .options import options
    from django.db.models import F
    from django.db import DatabaseError
    from .observability import clean_reason
    from .channel_state import ChannelConfigurationChanged,require_current
    requested=task.params.get('failure_ids',[])
    if (not isinstance(requested,list) or len(requested)>10000
            or any(type(pk) is not int or pk<1 for pk in requested)):
        raise ValueError('补抓范围无效。')
    requested=list(dict.fromkeys(requested))
    opts=options()
    automatic=bool(task.params.get('automatic'))
    rows=eligible(include_future=not automatic).filter(pk__in=requested)
    if automatic:
        rows=rows.filter(
            auto_attempts__lt=opts['failure_retry_rounds'],
            next_retry__lte=timezone.now(),
        )
    ids=list(rows.order_by('pk').values_list('pk',flat=True))
    passed=attempted=deferred=0
    skipped=len(requested)-len(ids)
    write_errors=[]
    automatic_attempted=[]
    channel_outcomes={}
    def mark_outcome(channel,success):
        state=channel_outcomes.setdefault(channel.pk,{'channel':channel,'success':False,'failed':False})
        if success:state['success']=True
        else:state['failed']=True
    for index, pk in enumerate(ids):
        if automatic and priority_crawl_pending(exclude_pk=task.pk):
            deferred=len(ids)-index
            break
        row_query=eligible(include_future=not automatic).select_related('channel').filter(pk=pk)
        if automatic:
            row_query=row_query.filter(
                auto_attempts__lt=opts['failure_retry_rounds'],
                next_retry__lte=timezone.now(),
            )
        row=row_query.first()
        if not row:
            skipped+=1
            continue
        attempted+=1
        try:
            if automatic:
                claimed=CrawlFailure.objects.filter(pk=pk,resolved=False,
                    auto_attempts__lt=opts['failure_retry_rounds'],
                    next_retry__lte=timezone.now()).update(auto_attempts=F('auto_attempts')+1)
                if not claimed:
                    skipped+=1
                    attempted-=1
                    continue
                automatic_attempted.append(pk)
            today=timezone.localdate()
            result=get_epg(row.channel,row.program_date,earliest_date=today)
            require_current(row.channel)
            if not result.get('epgs'):
                from .empty_channels import record
                if record(row.channel,row.program_date,result) is False:
                    require_current(row.channel)
                raise ValueError(result.get('msg') or '所有来源均未返回节目。')
            save_programmes(row.channel,result,date_range=(row.program_date,row.program_date))
            passed+=1
            mark_outcome(row.channel,True)
        except ChannelConfigurationChanged:
            skipped+=1
            attempted-=1
        except Exception as exc:
            try:
                if failed(row.channel,row.program_date,exc) is False:
                    skipped+=1
                    attempted-=1
                else:
                    mark_outcome(row.channel,False)
            except DatabaseError as error:
                reason=clean_reason(error)
                write_errors.append({'channel_id':row.channel_id,'date':row.program_date.isoformat(),
                                     'error':reason,'fetch_error':clean_reason(exc)})
                print(f'频道 {row.channel_id} 补抓失败记录未能写入，继续其他频道：{reason}',flush=True)
    if automatic and automatic_attempted:
        # A batch can run longer than failure_retry_minutes. Start the next
        # wait when this batch finishes so it cannot immediately loop forever.
        try:
            CrawlFailure.objects.filter(
                pk__in=automatic_attempted,
                resolved=False,
            ).update(
                next_retry=timezone.now()+datetime.timedelta(
                    minutes=opts['failure_retry_minutes']
                ),
            )
        except DatabaseError as error:
            print(
                '自动补抓冷却时间更新失败，继续结束任务：'+clean_reason(error),
                flush=True,
            )
    if channel_outcomes:
        from .channel_failure_disable import record_outcomes
        record_outcomes([
            (state['channel'],state['success'])
            for state in channel_outcomes.values()
            if state['success'] or state['failed']
        ],when=task.started_at or timezone.now())
    if passed:
        from utils.general import dirs
        from .xml_output import compress_xml, export_lock
        with export_lock(dirs['share']):
            for group in xmlinfo:
                _, filename = gen_xml(group)
                compress_xml(filename)
    if deferred:
        status='partial'
        summary=(f'失败项补抓 {passed}/{attempted} 成功，跳过 {skipped} 项，'
                 f'暂停 {deferred} 项（更高优先级抓取任务优先）；失败保留旧节目。')
    else:
        status='success' if passed==attempted else ('partial' if passed else 'failed')
        summary=f'失败项补抓 {passed}/{attempted} 成功，跳过 {skipped} 项（配置已变更、已过期、停用或达到自动补抓上限）；失败保留旧节目。'
    Task.objects.filter(pk=task.pk).update(
        status=status, details=write_errors, summary=summary,
    )
    if passed:
        from .git_push import queue_after_export
        queue_after_export(task)
