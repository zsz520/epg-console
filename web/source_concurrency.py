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


def run_jobs(jobs,timeout,on_result=None,*,source_limit=None):
    """jobs: [(source,label,callable)]; delivers results as they finish.

    A callable receives no arguments. A source with workers=1 is executed
    serially. Multiple sources use separate pools so one source can never consume
    another source's configured slots. At most source_limit source groups run
    together; a group releases its slot after its last job completes.
    """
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
    waiting=iter([(source,iter(rows),source_workers(source)) for source,rows in grouped.items()])
    # Only keep active workers' results in memory. Callbacks execute
    # in this caller's thread immediately, so partial success survives a timeout
    # and SQLite ingestion is never performed by the network worker threads.
    with ExitStack() as stack:
        pending={}
        active={}
        def activate_sources():
            while len(active)<source_limit:
                group=next(waiting,None)
                if group is None:break
                source,iterator,workers=group
                start_source(source,iterator,workers)
        def start_source(source,iterator,workers):
            pool=stack.enter_context(concurrent.futures.ThreadPoolExecutor(
                max_workers=workers,thread_name_prefix='epg-'+str(source)))
            active[source]={'pool':pool,'iterator':iterator,'running':0}
            for _ in range(workers):
                row=next(iterator,None)
                if row is None:break
                pending[pool.submit(execute,*row)]=source
                active[source]['running']+=1
        activate_sources()
        while pending:
            done,_=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                source=pending.pop(future)
                state=active[source]
                pool,iterator=state['pool'],state['iterator']
                index,label,result,error,elapsed=future.result()
                if on_result:on_result(index,label,result,error,elapsed)
                elif error:raise error
                row=next(iterator,None)
                if row is not None:
                    pending[pool.submit(execute,*row)]=source
                else:
                    state['running']-=1
                    if state['running']==0:
                        pool.shutdown(wait=True)
                        del active[source]
                        activate_sources()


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


def channel_job(channel_id,run_date,target_date,output,timeout,env=None):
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
        if result.get('ban')==1:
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
