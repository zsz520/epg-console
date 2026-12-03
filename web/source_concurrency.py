"""Run provider jobs concurrently while keeping each source isolated."""
import concurrent.futures
import datetime
import json
from pathlib import Path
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


def run_jobs(jobs,timeout,on_result=None):
    """jobs: [(source,label,callable)]; delivers results as they finish.

    A callable receives no arguments. A source with workers=1 is executed
    serially. Multiple sources use separate pools so one source can never consume
    another source's configured slots.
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
    # Only keep one source-sized batch of results in memory. Callbacks execute
    # in this caller's thread immediately, so partial success survives a timeout
    # and SQLite ingestion is never performed by the network worker threads.
    with ExitStack() as stack:
        pending={}
        for source,rows in grouped.items():
            workers=source_workers(source)
            pool=stack.enter_context(concurrent.futures.ThreadPoolExecutor(
                max_workers=workers,thread_name_prefix='epg-'+str(source)))
            iterator=iter(rows)
            for _ in range(workers):
                row=next(iterator,None)
                if row is None:break
                pending[pool.submit(execute,*row)]=(pool,iterator)
        while pending:
            done,_=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                pool,iterator=pending.pop(future)
                index,label,result,error,elapsed=future.result()
                if on_result:on_result(index,label,result,error,elapsed)
                elif error:raise error
                row=next(iterator,None)
                if row is not None:pending[pool.submit(execute,*row)]=(pool,iterator)


def catalog_job(source,result_file,timeout,env=None):
    def operation():
        result_file.unlink(missing_ok=True)
        completed=_command([sys.executable,'-m','web.catalog_runner',source,str(result_file)],timeout,env)
        if not result_file.exists():
            raise ValueError(f'来源执行失败（{source} 未返回结果，退出码 {completed.returncode}），详情见运行日志。')
        payload=json.loads(result_file.read_text(encoding='utf-8'))
        if not isinstance(payload,dict):
            raise ValueError('来源执行结果格式异常。')
        if completed.returncode or payload.get('status')=='failed':
            raise ValueError(payload.get('error') or '来源执行失败。')
        result_file.unlink(missing_ok=True)
        return payload
    return operation


def channel_job(channel_id,run_date,target_date,output,timeout,env=None):
    def operation():
        def run_once(path):
            path.unlink(missing_ok=True)
            _command([sys.executable,'-m','crawl.channel_runner',str(channel_id),run_date.isoformat(),target_date.isoformat(),str(path)],timeout,env)
            if not path.exists():
                raise ValueError(f'频道 {channel_id} 抓取进程未返回结果。')
            payload=json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(payload,dict) or not isinstance(payload.get('result'),dict):
                raise ValueError(f'频道 {channel_id} 抓取结果格式异常。')
            path.unlink(missing_ok=True)
            return _restore_result(payload['result'])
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
