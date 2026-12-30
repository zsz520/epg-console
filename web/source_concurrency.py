"""Run provider jobs concurrently while keeping each source isolated."""
import concurrent.futures
import datetime
import json
from contextlib import ExitStack
import subprocess
import sys
import time

MAX_WORKERS=8


def source_workers(source):
    try:
        from .models import SourceEnvironment
        value=SourceEnvironment.objects.filter(source_id=source).values_list('workers',flat=True).first()
        return max(1,min(MAX_WORKERS,int(value or 1)))
    except Exception:
        return 1


def _command(command,timeout,env=None):
    return subprocess.run(command,timeout=timeout,env=env)


def retryable_epg_result(result,error=None,*,target_date=None,run_date=None):
    """Return whether one failed EPG job should join the next source round."""
    if error or not isinstance(result,dict):
        return True
    if result.get('epgs'):
        return False
    # An all-identical/placeholder schedule is deterministic content, not a
    # transient transport error. The next scheduled/auto-retry run can try it
    # again, but repeating it two more times seconds later only wastes source
    # requests and makes every rolling task noisy.
    if result.get('placeholder_schedule'):
        return False
    if target_date is not None and run_date is not None and target_date>run_date:
        from .empty_channels import is_future_unpublished_result
        if result.get('all_sources_empty') or is_future_unpublished_result(result):
            return False
    return True


def format_epg_source(result):
    """Describe a successful result, including an automatic fallback source."""
    if not isinstance(result,dict):
        return '未知来源'
    source=str(result.get('source') or '未知来源')
    fallback=str(result.get('fallback_from') or '').strip()
    if not fallback or fallback==source:
        return source
    reason=str(result.get('fallback_reason') or '').strip()
    if len(reason)>80:
        reason=reason[:77]+'…'
    detail=f'；主来源 {fallback} 失败'+(f'：{reason}' if reason else '')
    return f'{source}（备用来源，自动切换{detail}）'


def run_jobs(jobs,timeout,on_result=None,*,source_limit=None,
             retry_rounds=1,retry_delay_seconds=0,should_retry=None):
    """jobs: [(source,label,callable)]; delivers results as they finish.

    A callable receives no arguments. A source with workers=1 is executed
    serially. Multiple sources use separate pools so one source can never consume
    another source's configured slots. At most source_limit source groups run
    together. When retry_rounds is greater than one, every source first finishes
    a complete round, then retries only its failed jobs together in the next
    round; a group releases its slot after its final round completes.
    """
    retry_rounds=max(1,int(retry_rounds or 1))
    retry_delay_seconds=max(0.0,float(retry_delay_seconds or 0))
    def execute(index,label,operation):
        started=time.monotonic()
        try:
            result=operation()
            output=(result,'')
        except Exception as exc:
            output=(None,exc)
        return index,label,output[0],output[1],time.monotonic()-started
    grouped={}
    for index,job in enumerate(jobs):
        source,label,operation=job[:3]
        grouped.setdefault(source,[]).append((index,label,operation))
    if source_limit is None:
        from .options import options
        source_limit=options()['source_concurrency']
    source_limit=max(1,min(MAX_WORKERS,int(source_limit)))
    # Freeze both levels at task start; later settings edits affect the next task.
    waiting=iter([(source,rows,source_workers(source)) for source,rows in grouped.items()])
    # Only keep active workers' results in memory. Callbacks execute
    # in this caller's thread immediately, so partial success survives a timeout
    # and SQLite ingestion is never performed by the network worker threads.
    with ExitStack() as stack:
        pending={}
        active={}
        def fill_round(source,state):
            while state['running']<state['workers'] and not state['exhausted']:
                row=next(state['iterator'],None)
                if row is None:
                    state['exhausted']=True
                    break
                state['running']+=1
                pending[state['pool'].submit(execute,*row)]=(source,row)
        def start_round(source,state,rows,round_no):
            state['round']=round_no
            state['iterator']=iter(rows)
            state['retry_jobs']=[]
            state['ready_at']=None
            state['exhausted']=False
            if round_no>1:
                print(
                    f'{source or "未配置来源"} 第 {round_no}/{retry_rounds} 轮'
                    f'统一重试 {len(rows)} 个失败项',
                    flush=True,
                )
            fill_round(source,state)
        def activate_sources():
            while len(active)<source_limit:
                group=next(waiting,None)
                if group is None:break
                start_source(*group)
        def start_source(source,rows,workers):
            pool=stack.enter_context(concurrent.futures.ThreadPoolExecutor(
                max_workers=workers,thread_name_prefix='epg-'+str(source)))
            state={
                'pool':pool,'workers':workers,'running':0,'round':0,
                'iterator':None,'retry_jobs':[],'next_jobs':[],
                'ready_at':None,'exhausted':False,
            }
            active[source]=state
            start_round(source,state,rows,1)
        def finish_source(source,state):
            state['pool'].shutdown(wait=True)
            del active[source]
            activate_sources()
        def resume_ready_rounds():
            now=time.monotonic()
            for source,state in list(active.items()):
                ready_at=state['ready_at']
                if ready_at is None or now<ready_at:
                    continue
                rows=state['retry_jobs']
                start_round(source,state,rows,state['round']+1)
        activate_sources()
        while pending or active:
            resume_ready_rounds()
            if not pending:
                delays=[
                    max(0.0,state['ready_at']-time.monotonic())
                    for state in active.values()
                    if state['ready_at'] is not None
                ]
                if delays:
                    time.sleep(min(delays))
                    continue
                for source,state in list(active.items()):
                    if state['running']==0 and state['exhausted']:
                        finish_source(source,state)
                if not active:
                    break
                continue
            delays=[
                max(0.0,state['ready_at']-time.monotonic())
                for state in active.values()
                if state['ready_at'] is not None
            ]
            wait_timeout=min(delays) if delays else None
            done,_=concurrent.futures.wait(
                pending,timeout=wait_timeout,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            if not done:
                continue
            for future in done:
                source,row=pending.pop(future)
                state=active[source]
                index,label,result,error,elapsed=future.result()
                state['running']-=1
                retry=(
                    retry_rounds>1
                    and state['round']<retry_rounds
                    and should_retry is not None
                    and should_retry(index,label,result,error or None)
                )
                if retry:
                    state['next_jobs'].append(row)
                else:
                    if on_result:on_result(index,label,result,error,elapsed)
                    elif error:raise error
                if not state['exhausted']:
                    fill_round(source,state)
                if state['exhausted'] and state['running']==0:
                    if state['next_jobs'] and state['round']<retry_rounds:
                        state['retry_jobs']=sorted(
                            state['next_jobs'],key=lambda item:item[0]
                        )
                        state['next_jobs']=[]
                        state['ready_at']=time.monotonic()+retry_delay_seconds
                    else:
                        finish_source(source,state)


def catalog_job(source,result_file,timeout,env=None):
    def operation():
        result_file.unlink(missing_ok=True)
        try:
            completed=_command([sys.executable,'-m','web.catalog_runner',source,str(result_file)],timeout,env)
            if not result_file.exists():
                raise ValueError(f'来源执行失败（{source} 未返回结果，退出码 {completed.returncode}），详情见运行日志。')
            payload=json.loads(result_file.read_text(encoding='utf-8'))
            if not isinstance(payload,dict):
                raise ValueError('来源执行结果格式异常。')
            if completed.returncode or payload.get('status')=='failed':
                raise ValueError(payload.get('error') or '来源执行失败。')
            return payload
        finally:
            result_file.unlink(missing_ok=True)
    return operation


def channel_job(channel_id,run_date,target_date,output,timeout,env=None,
                round_retry=False):
    def operation():
        def run_once(path):
            path.unlink(missing_ok=True)
            try:
                completed=_command([sys.executable,'-m','crawl.channel_runner',str(channel_id),run_date.isoformat(),target_date.isoformat(),str(path)],timeout,env)
                if completed.returncode:
                    raise ValueError(f'频道 {channel_id} 抓取进程异常退出（退出码 {completed.returncode}），详情见运行日志。')
                if not path.exists():
                    raise ValueError(f'频道 {channel_id} 抓取进程未返回结果。')
                payload=json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(payload,dict) or not isinstance(payload.get('result'),dict):
                    raise ValueError(f'频道 {channel_id} 抓取结果格式异常。')
                return _restore_result(payload['result'])
            finally:
                path.unlink(missing_ok=True)
        result=run_once(output)
        if result.get('ban')==1 and not round_retry:
            result=run_once(output.with_name(output.stem+'-retry'+output.suffix))
        return result
    return operation


def _restore_result(value):
    """Restore ISO dates that child processes had to serialize as JSON strings."""
    if isinstance(value,list):return [_restore_result(item) for item in value]
    if not isinstance(value,dict):return value
    result={key:_restore_result(item) for key,item in value.items()}
    for key in ('starttime','endtime'):
        if isinstance(result.get(key),str) and result[key]:
            try:result[key]=datetime.datetime.fromisoformat(result[key])
            except ValueError:pass
    for key in ('program_date','last_program_date'):
        if isinstance(result.get(key),str) and result[key]:
            try:result[key]=datetime.date.fromisoformat(result[key])
            except ValueError:pass
    return result
