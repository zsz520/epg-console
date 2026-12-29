import datetime
from datetime import timedelta
import os
from pathlib import Path
import subprocess
import sys
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'epg.docker_settings')
import django
django.setup()
from .models import Task
from .catalog import SOURCE_NAMES
from .runtime_config import get_config


def _epg_target_dates(run_date, opts, task):
    if task.params.get('rolling_refresh'):
        return [run_date]
    return [run_date + timedelta(days=day) for day in range(opts['crawl_days'])]


def _supports_target_date(source_ids, day, future_limits):
    if day <= 0:
        return True
    return any(
        future_limits.get(source_id) is None or day <= future_limits[source_id]
        for source_id in source_ids
    )


def main(pk):
    from .options import apply_runtime_options
    opts = apply_runtime_options()
    task = Task.objects.get(pk=pk)
    if task.kind == 'notify':
        from .notifications import run
        run(task)
        return
    if task.kind == 'logo':
        from .logos import run
        from .change_history import capture
        with capture(task.requested_by, f'批量转存台标 · 任务 #{task.pk}'):
            run(task)
        return
    if task.kind == 'push':
        from .git_push import run
        run(task)
        return
    if task.kind == 'epg_override':
        from .epg_override import run
        run(task)
        return
    if task.kind == 'xmltv' and task.source == '' and 'feed_ids' not in task.params:
        from .models import XmltvFeed
        inherited_ids = list(XmltvFeed.objects.filter(enabled=True, schedule_mode='inherit')
                             .values_list('pk', flat=True))
        if task.params.get('automatic') or task.params.get('schedule_scope') == 'global':
            task.params = {**task.params, 'feed_ids': inherited_ids}
            task.save(update_fields=['params'])
    if task.kind in ('retry','backup','restore','cleanup'):
        if task.kind=='retry':
            from .failures import run
            run(task);return
        if task.kind=='backup':
            from .backups import create
            name=create()
            Task.objects.filter(pk=pk).update(status='success',summary='完整备份已生成，可到维护中心下载。',details=[{'backup':name}]);return
        if task.kind=='cleanup':
            from .maintenance import execute,candidates
            from django.utils import timezone
            plan=candidates() if task.params.get('automatic') else task.params.get('plan',[])
            cutoff=task.params.get('cutoff') or (timezone.now()-datetime.timedelta(days=opts['cleanup_log_days'])).isoformat()
            files,rows=execute(plan,cutoff)
            Task.objects.filter(pk=pk).update(status='success',summary=f'已清理 {files} 个旧文件、{rows} 条抓取日志；频道、节目和来源均保留。');return
        if task.kind=='restore':
            if not task.requested_by or not task.requested_by.is_active or not task.requested_by.is_superuser:raise PermissionError('恢复仅限当前有效管理员。')
            from .backups import request_restore
            request_restore(task.params)
            Task.objects.filter(pk=pk).update(status='success',summary='备份已确认，单容器将自动重启恢复；恢复后使用备份中的账号登录。分容器模式请停止 crawler 后重启 web。')
            return
    if task.kind=='purge':
        from .programme_management import execute
        from .tasks import enqueue
        from django.db import transaction
        with transaction.atomic():
            count=execute(task.params)
            export,_=enqueue('xml',user=task.requested_by,params={'after_purge':task.pk})
            Task.objects.filter(pk=pk).update(status='success',summary=f'已删除 {count} 条节目；频道和来源配置保留。XML 更新任务 #{export.pk} 已排队。')
        return
    from .xmltv import refresh_feeds_for_task
    if task.kind == 'xmltv':
        xmltv_results = refresh_feeds_for_task(task)
        passed = sum(row['status'] == 'success' for row in xmltv_results)
        Task.objects.filter(pk=pk).update(status='success' if passed == len(xmltv_results) else ('partial' if passed else 'failed'),
            summary=f'{passed}/{len(xmltv_results)} 个 XMLTV 来源更新成功；成功来源已同步目录，失败时保留原数据。节目入库请执行抓取节目单。')
        return
    if task.kind == 'catalog':
        source_timeout = get_config().source_timeout_seconds
        results = []
        if task.source:
            sources = [task.source]
        elif task.params.get('sources'):
            sources = list(dict.fromkeys(task.params['sources']))
        elif task.params.get('all_sources'):
            sources = [key for key in SOURCE_NAMES if key != 'xmltv']
        else:
            selected = opts['catalog_sources']
            sources = [key for key in SOURCE_NAMES if key != 'xmltv' and (not selected or key in selected)]
        if not sources:
            Task.objects.filter(pk=pk).update(status='failed', summary='当前自动刷新范围没有已加载来源，请检查来源范围或启用来源文件。')
            return
        catalog_results={}
        jobs=[]
        for source in sources:
            if source=='xmltv' or source not in SOURCE_NAMES:
                continue
            result_file=Path(os.getenv('EPG_DATA_DIR','/data'))/'tasks'/f'{pk}-{source}.json'
            def operation(source=source,result_file=result_file):
                last_error=None
                for attempt in range(1,opts['catalog_retries']+1):
                    try:
                        from .source_concurrency import catalog_job
                        payload=catalog_job(source,result_file,source_timeout)()
                        return {**payload,'attempts':attempt}
                    except Exception as exc:
                        from crawl.source_utils import error_message, normalize_source_error
                        from .observability import observe
                        error=normalize_source_error(
                            SOURCE_NAMES.get(source,source),
                            (
                                f'单个来源目录抓取超过 {source_timeout} 秒，已保留原目录；可在设置中心调整超时。'
                                if isinstance(exc,subprocess.TimeoutExpired)
                                else error_message(exc)
                            ),
                        )
                        last_error={'source':source,'status':'failed','error':error,'attempts':attempt}
                        observe(source,'catalog',False,error,
                                elapsed=source_timeout if isinstance(exc,subprocess.TimeoutExpired) else 0,
                                error=exc)
                        print(f'{source} 第 {attempt}/{opts["catalog_retries"]} 次获取失败：{exc}',flush=True)
                        if attempt<opts['catalog_retries']:
                            import time
                            time.sleep(opts['catalog_retry_delay_seconds'])
                return last_error
            jobs.append((source,SOURCE_NAMES[source],operation))
        def complete(index,label,result,error,elapsed):
            source=jobs[index][0]
            if result is None:
                from crawl.source_utils import normalize_source_error
                result={'source':source,'status':'failed',
                        'error':normalize_source_error(
                            SOURCE_NAMES.get(source,source),error,
                        )}
            elif result.get('status')!='failed':
                try:
                    from .catalog import refresh_catalog
                    from .observability import observe
                    rows=result.pop('rows',[])
                    refreshed=refresh_catalog(source,rows)
                    observe(source,'catalog',True,f'获取 {refreshed["total"]} 个频道。',
                            elapsed=result.get('elapsed',0))
                    result={**result,**refreshed,'status':'success'}
                except Exception as exc:
                    from crawl.source_utils import error_message
                    from .observability import observe
                    message=error_message(exc)
                    observe(source,'catalog',False,message,elapsed=result.get('elapsed',0),error=exc)
                    result={'source':source,'status':'failed','error':message}
            result['name']=SOURCE_NAMES[source]
            catalog_results[source]=result
            done=len(catalog_results)
            Task.objects.filter(pk=pk).update(
                details=[catalog_results[key] for key in sources if key in catalog_results],
                summary=f'已处理 {done}/{len(sources)} 个来源')
        if jobs:
            from .source_concurrency import run_jobs
            run_jobs(jobs,source_timeout,complete,source_limit=opts['source_concurrency'])
        for source in sources:
            if source=='xmltv':
                result={'source':source,'status':'failed','name':'XMLTV',
                        'error':'XMLTV 已独立更新，请提交“更新 XMLTV 来源”任务。'}
            elif source not in SOURCE_NAMES:
                result={'source':source,'status':'failed','error':'来源未注册或已停用，请检查来源文件。','name':source}
            elif source in catalog_results:
                result=catalog_results[source]
            else:
                result={'source':source,'status':'failed','error':'来源任务未返回结果。','name':source}
            results.append(result)
        passed = sum(r['status'] == 'success' for r in results)
        Task.objects.filter(pk=pk).update(
            status='success' if passed == len(results) else ('partial' if passed else 'failed'),
            summary=f'{passed}/{len(results)} 个来源更新成功；失败或空列表保留原有目录。',details=results)
        if task.params.get('environment_crawl') and task.source != 'xmltv':
            queue_environment_epg(task)
    else:
        from crawl.crawl import gen_xml
        if task.kind == 'epg':
            from django.utils import timezone
            from .models import Channel, Epg, RuntimeConfig
            from .source_concurrency import (
                channel_job, format_epg_source, retryable_epg_result, run_jobs,
            )
            from .catalog import parse_mapping_entries
            from crawl.source_registry import registry
            run_date=timezone.localdate()
            config=get_config()
            rolling=bool(task.params.get('rolling_refresh'))
            channel_outcomes={}
            daily_full=bool(opts['daily_first_full_refresh'] and not rolling
                and not task.params.get('channel_ids')
                and not os.getenv('EPG_CHANNEL_IDS') and config.last_daily_full_refresh!=run_date)
            channels=Channel.objects.filter(ineed=1,has_epg=1)
            if task.params.get('channel_ids'):
                channels=channels.filter(pk__in=task.params['channel_ids'])
            if task.params.get('environment_crawl') and task.source:
                source=task.source
                channels=channels.filter(pk__in=[
                    channel.pk for channel in channels
                    if any(key==source for key,_ in parse_mapping_entries(channel.channel_id))
                ])
            channels=list(channels)
            channel_snapshots={channel.pk:channel for channel in channels}
            from .channel_state import (
                ChannelConfigurationChanged, is_current, require_current,
            )
            jobs=[]
            job_keys=[]
            target_dates=_epg_target_dates(run_date,opts,task)
            registered,_=registry()
            future_limits={
                source_id:getattr(source,'future_days',None)
                for source_id,source in registered.items()
            }
            output_dir=Path(os.getenv('EPG_DATA_DIR','/data'))/'tasks'
            for target_date in target_dates:
                eligible=set(Channel.get_crawl_channels(Channel,target_date).values_list('pk',flat=True))
                day= (target_date-run_date).days
                for channel in channels:
                    if day>0:
                        if task.params.get('environment_crawl') and task.source:
                            candidate_sources=(task.source,)
                        else:
                            try:
                                candidate_sources=tuple(
                                    source for source,_ in parse_mapping_entries(channel.channel_id)
                                )
                            except Exception:
                                candidate_sources=()
                        if not _supports_target_date(candidate_sources,day,future_limits):
                            continue
                    if daily_full:
                        selected=True
                    else:
                        selected=bool(task.params.get('channel_ids')) or channel.pk in eligible
                        if opts['enable_recrawl'] and opts['refresh_existing'] and day<opts['recrawl_days']:
                            selected=True
                    if selected:
                        output=output_dir/f'{pk}-{channel.pk}-{target_date.isoformat()}.json'
                        env=os.environ.copy()
                        if task.params.get('environment_crawl') and task.source:
                            env['EPG_SOURCE_ONLY']=task.source
                        if task.params.get('channel_ids'):
                            env['EPG_CHANNEL_IDS']=','.join(map(str,task.params['channel_ids']))
                        env['EPG_ROUND_RETRY']='1'
                        job_source=task.source if task.params.get('environment_crawl') and task.source else channel.source
                        jobs.append((job_source,f'{channel.name} · {target_date}',
                            channel_job(channel.pk,run_date,target_date,output,
                                        config.task_timeout_seconds,env,round_retry=True)))
                        job_keys.append((channel.pk,target_date))
            def mark_outcome(channel,success):
                state=channel_outcomes.setdefault(channel.pk,{'success':False,'failed':False})
                if success:state['success']=True
                else:state['failed']=True
            def fail_result(channel,target_date,reason,result=None,label_text='抓取失败'):
                tried=[]
                if isinstance(result,dict):
                    tried=list(dict.fromkeys(
                        result.get('failed_sources')
                        or result.get('tried_sources')
                        or []
                    ))
                tried_text=(
                    f'（已依次尝试来源：{"、".join(tried)}）' if tried else ''
                )
                if target_date > run_date:
                    print(
                        f'{channel.name} · {target_date} 未来日期尚未发布，'
                        f'跳过抓取（不记录补抓）：{reason}',
                        flush=True,
                    )
                    return
                print(
                    f'{channel.name} · {target_date} {label_text}{tried_text}：{reason}',
                    flush=True,
                )
                from .failures import failed
                if failed(channel,target_date,reason) is False:
                    raise ChannelConfigurationChanged('频道抓取配置已变更，旧失败结果已跳过。')
                mark_outcome(channel,False)
            def save_result(index,label,result,error,elapsed):
                if index>=len(job_keys):
                    return
                channel_id,target_date=job_keys[index]
                channel=channel_snapshots[channel_id]
                require_current(channel)
                if not isinstance(result,dict):
                    fail_result(
                        channel,target_date,
                        error or '频道抓取进程未返回有效结果。',
                        result,
                    )
                    return
                if result.get('ban')==1:
                    fail_result(
                        channel,target_date,
                        result.get('msg') or '来源持续拒绝请求。',
                        result,
                    )
                    return
                if result.get('worker_error'):
                    fail_result(
                        channel,target_date,
                        result.get('msg') or '频道抓取进程执行异常。',
                        result,
                    )
                    return
                from .empty_channels import record
                if record(channel,target_date,result) is False:
                    raise ChannelConfigurationChanged('频道抓取配置已变更，旧结果已跳过。')
                if result.get('epgs'):
                    try:
                        if not isinstance(result.get('last_program_date'),datetime.date):
                            result['last_program_date']=target_date
                        from .ingest import save_programmes
                        # A provider may return several days at once. Save only
                        # this job's date, retaining prior-day context on normal runs.
                        target_rows=[row for row in result['epgs'] if row['program_date']==target_date]
                        if rolling:
                            existing=Epg.objects.filter(
                                channel_id=str(channel.pk),program_date=target_date
                            ).count()
                            if existing and len(target_rows)<existing:
                                print(f'{label}：滚动补全返回 {len(target_rows)} 条，少于已有 {existing} 条，已保留原数据。',flush=True)
                                mark_outcome(channel,True)
                                return
                        result={**result,'epgs':target_rows}
                        saved=(save_programmes(channel,result,date_range=(target_date,target_date))
                               if daily_full else save_programmes(channel,result))
                        print(
                            f'{label} 来源 {format_epg_source(result)}：'
                            f'已保存 {saved} 条节目。',
                            flush=True,
                        )
                        mark_outcome(channel,True)
                    except ChannelConfigurationChanged:
                        raise
                    except Exception as exc:
                        fail_result(
                            channel,target_date,exc,result,
                            label_text='保存失败',
                        )
                else:
                    fail_result(
                        channel,target_date,
                        result.get('msg') or '所有来源均未返回节目。',
                        result,
                    )
            write_errors=[]
            skipped_results=[]
            def safe_save_result(index,label,result,error,elapsed):
                from django.db import DatabaseError
                try:
                    save_result(index,label,result,error,elapsed)
                except ChannelConfigurationChanged as exc:
                    channel_id,target_date=job_keys[index]
                    skipped_results.append({'channel_id':channel_id,'date':target_date.isoformat(),
                                            'status':'skipped','message':str(exc)})
                    print(f'{label}：{exc}',flush=True)
                except DatabaseError as exc:
                    from .observability import clean_reason
                    reason=clean_reason(exc)
                    channel_id,target_date=job_keys[index]
                    write_errors.append({'channel_id':channel_id,'date':target_date.isoformat(),'error':reason})
                    print(f'{label} 数据库写入及失败记录均未完成，已保留原数据，继续其他频道：{reason}',flush=True)
            def should_retry_epg(index,label,result,error):
                if index>=len(job_keys):
                    return False
                channel_id,target_date=job_keys[index]
                channel=channel_snapshots.get(channel_id)
                if channel is None:
                    return False
                try:
                    if not is_current(channel):
                        return False
                except Exception:
                    return False
                return retryable_epg_result(
                    result,error,target_date=target_date,run_date=run_date,
                )
            if jobs:
                mode='滚动补全' if rolling else '抓取'
                Task.objects.filter(pk=pk).update(summary=f'正在{mode} {len(jobs)} 个频道/日期；最多同时运行 {opts["source_concurrency"]} 个来源，来源内部并发按环境变量页配置')
                run_jobs(
                    jobs,config.task_timeout_seconds,safe_save_result,
                    source_limit=opts['source_concurrency'],
                    retry_rounds=opts['retries'],
                    retry_delay_seconds=opts['retry_delay_seconds'],
                    should_retry=should_retry_epg,
                )
            if channel_outcomes:
                from .channel_failure_disable import record_outcomes
                record_outcomes([
                    (channel_snapshots[channel_id],state['success'])
                    for channel_id,state in channel_outcomes.items()
                    if (state['success'] or state['failed']) and channel_id in channel_snapshots
                ],when=task.started_at or timezone.now())
            if daily_full:
                from .runtime_config import clear_config_cache
                RuntimeConfig.objects.filter(pk=config.pk).update(last_daily_full_refresh=run_date)
                clear_config_cache()
                print(f'{run_date} 每日首次全量重抓轮次已完成。',flush=True)
            if opts['enable_retention']:
                cutoff=run_date-timedelta(days=opts['retain_days'])
                Epg.objects.filter(program_date__lt=cutoff).delete()
            from utils.general import dirs, xmlinfo
            from .xml_output import compress_xml, export_lock
            with export_lock(dirs['share']):
                for sort in xmlinfo:
                    _, filename = gen_xml(sort)
                    compress_xml(filename)
                from crawl.crawl import gen_test_m3u
                gen_test_m3u(
                    Channel.get_need_channels(Channel, 'all')[0],
                    dirs['testm3u_dir'],
                )
            ids=[str(channel.pk) for channel in channels]
            covered=Epg.objects.filter(channel_id__in=ids,program_date=run_date).values('channel_id').distinct().count()
            from .models import CrawlFailure
            failures=CrawlFailure.objects.filter(channel_id__in=ids,resolved=False,
                last_failed__gte=task.started_at or task.created_at,program_date__gte=timezone.localdate()).count()+len(write_errors)
            status='success' if covered==len(ids) else ('partial' if covered or not ids else 'failed')
            if skipped_results:status='partial'
            if failures:status='partial' if covered or skipped_results else 'failed'
            prefix='滚动补全完成；已生成 XML；今日' if rolling else '已生成 XML；今日'
            Task.objects.filter(pk=pk).update(status=status,details=write_errors+skipped_results,
                summary=f'{prefix} {covered}/{len(ids)} 个启用频道有节目数据。本轮失败项 {failures} 个，配置已变更跳过 {len(skipped_results)} 项。失败可在维护中心补抓，跳过项请按新配置重新抓取。XMLTV 频道读取已有本地快照，文件更新请提交独立任务。')
            from .git_push import queue_after_export
            queue_after_export(task)
        else:
            from utils.general import dirs, xmlinfo
            from .models import Channel
            from .xml_output import compress_xml, export_lock
            with export_lock(dirs['share']):
                for sort in xmlinfo:
                    _, filename = gen_xml(sort)
                    compress_xml(filename)
                from crawl.crawl import gen_test_m3u
                gen_test_m3u(
                    Channel.get_need_channels(Channel, 'all')[0],
                    dirs['testm3u_dir'],
                )
            from .git_push import queue_after_export
            queue_after_export(task)


def queue_environment_epg(task):
    from .models import Channel
    from .catalog import parse_mapping_entries
    from .tasks import enqueue
    ids=[]
    for channel in Channel.objects.filter(ineed=1,has_epg=1):
        try:
            if any(source==task.source for source,_ in parse_mapping_entries(channel.channel_id)):
                ids.append(channel.pk)
        except Exception:continue
    if ids:
        child,_=enqueue('epg',source=task.source,user=task.requested_by,
            params={'environment_crawl':True,'channel_ids':ids})
        Task.objects.filter(pk=task.pk).update(summary=Task.objects.get(pk=task.pk).summary+f' 节目任务 #{child.pk} 已提交（{len(ids)} 个已配置频道）。')
    else:
        Task.objects.filter(pk=task.pk).update(summary=Task.objects.get(pk=task.pk).summary+' 尚无已启用频道配置此来源；请从目录添加频道后抓取节目。')


if __name__ == '__main__':
    main(int(sys.argv[1]))
