"""Persistent tasks executed by the locked background worker process."""
import os
from pathlib import Path
from contextlib import contextmanager
import signal
import subprocess
import sys
import threading
import time
import fcntl
from django.db import close_old_connections, connection
from django.utils import timezone
from .models import Task
from .runtime_config import get_config

DATA = Path(os.getenv('EPG_DATA_DIR', '/data'))
HEARTBEAT_INTERVAL = 10
SCHEDULE_INTERVAL = 5

CRAWL_KINDS = frozenset({
    'epg', 'epg_override', 'retry', 'restore', 'purge',
})
CATALOG_KINDS = frozenset({'catalog'})
XMLTV_KINDS = frozenset({'xmltv'})
EXPORT_KINDS = frozenset({'xml', 'push'})
MAINTENANCE_KINDS = frozenset({'backup', 'cleanup'})
LOGO_KINDS = frozenset({'logo'})
NOTIFY_KINDS = frozenset({'notify'})
EXCLUSIVE_KINDS = frozenset({'restore', 'purge'})
LANES = (
    ('crawl', CRAWL_KINDS, 'crawl.lock'),
    ('catalog', CATALOG_KINDS, None),
    ('xmltv', XMLTV_KINDS, None),
    ('export', EXPORT_KINDS, None),
    ('maintenance', MAINTENANCE_KINDS, None),
    ('logo', LOGO_KINDS, None),
    ('notify', NOTIFY_KINDS, None),
)
_claim_lock = threading.Lock()


@contextmanager
def enqueue_lock():
    """Serialize task deduplication across web threads and worker processes."""
    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / 'enqueue.lock').open('a+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def enqueue(kind, source='', user=None, params=None):
    with enqueue_lock():
        # A web thread can hold an idle SQLite connection from an earlier
        # request. Refresh it after acquiring the cross-process lock so every
        # caller evaluates deduplication against the latest committed state.
        # Closing a caller-owned transaction marks it unusable on file-backed
        # SQLite. Keep it alive so enqueue commits or rolls back with the caller.
        if not connection.in_atomic_block:
            close_old_connections()
        if kind == 'push':
            # A push already in flight read an older snapshot. Keep one
            # follow-up queued so exports completed during that push are not
            # silently skipped; the export lane still runs pushes serially.
            existing = Task.objects.filter(kind='push', status='queued').first()
            if existing:
                return existing, False
            return Task.objects.create(
                kind=kind, source=source, requested_by=user, params=params or {}
            ), True
        selection_key = {'xmltv':'feed_ids', 'catalog':'sources'}.get(kind, 'channel_ids')
        explicit_all = kind == 'catalog' and (params or {}).get('all_sources')
        if kind in ('epg', 'catalog', 'xmltv') and not source and not (params or {}).get(selection_key) and not explicit_all:
            for candidate in Task.objects.filter(kind=kind, source='', status__in=['queued', 'running']).order_by('pk'):
                if not candidate.params.get(selection_key):
                    return candidate, False
        existing = Task.objects.filter(kind=kind, source=source, params=params or {}, status__in=['queued', 'running']).first()
        if existing:
            return existing, False
        return Task.objects.create(kind=kind, source=source, requested_by=user, params=params or {}), True


def is_full_epg_task(task):
    params = task.params or {}
    return (
        task.kind == 'epg'
        and not task.source
        and not params.get('channel_ids')
        and not params.get('rolling_refresh')
    )


def higher_priority_crawl_pending(exclude_pk=None):
    """Return whether scheduled or manual crawl work should run before retry."""
    rows = Task.objects.filter(
        kind__in=CRAWL_KINDS,
        status__in=['queued', 'running'],
    )
    if exclude_pk is not None:
        rows = rows.exclude(pk=exclude_pk)
    for task in rows.only('kind', 'params'):
        if task.kind == 'retry' and (task.params or {}).get('automatic'):
            continue
        return True
    return False


def task_priority(task):
    if task.kind == 'notify':
        return -30
    if task.kind == 'xml':
        return -20
    if task.kind == 'push':
        return -10
    if task.kind == 'restore':
        return -5
    if task.kind == 'purge':
        return -4
    if task.kind == 'cleanup':
        return 10
    if task.kind == 'retry' and (task.params or {}).get('automatic'):
        return 1
    return 0


def next_queued_task(kinds=None):
    query = Task.objects.filter(status='queued')
    if kinds is not None:
        query = query.filter(kind__in=tuple(kinds))
    queued = list(query.only('pk', 'kind', 'source', 'params'))
    return min(queued, key=lambda task: (task_priority(task), task.pk), default=None)


def claim_next_task(kinds):
    """Atomically claim the next task for one independent execution lane."""
    kinds = tuple(kinds)
    if not kinds:
        return None
    with _claim_lock:
        if Task.objects.filter(
            status='running', kind__in=EXCLUSIVE_KINDS
        ).exists():
            return None
        exclusive_queued = Task.objects.filter(
            status='queued', kind__in=EXCLUSIVE_KINDS
        ).exists()
        if exclusive_queued:
            if not set(kinds) & EXCLUSIVE_KINDS:
                return None
            if Task.objects.filter(status='running').exists():
                return None
        queued = list(
            Task.objects.filter(status='queued', kind__in=kinds)
            .only('pk', 'kind', 'source', 'params')
        )
        if not queued:
            return None
        task = min(
            queued,
            key=lambda item: (task_priority(item), item.pk),
        )
        started = timezone.now()
        claimed = Task.objects.filter(
            pk=task.pk, status='queued'
        ).update(
            status='running',
            started_at=started,
            summary='任务已开始执行…',
        )
        if not claimed:
            return None
        task.status = 'running'
        task.started_at = started
        return task


def heartbeat():
    (DATA / 'worker-heartbeat').touch()


def run_job(task, stopping):
    try:
        _run_job(task, stopping)
    except Exception as exc:
        from crawl.source_utils import error_message
        message='任务启动或执行失败：'+error_message(exc)
        print(message,flush=True)
        finished_at=timezone.now()
        Task.objects.filter(pk=task.pk,status='running').update(
            status='failed',summary=message,finished_at=finished_at)
        task.status='failed'
        task.summary=message
        task.finished_at=finished_at


def stop_child(child):
    """Terminate the complete task process group, including provider subprocesses."""
    for sig,seconds in ((signal.SIGTERM,5),(signal.SIGKILL,5)):
        try:
            os.killpg(child.pid,sig)
        except ProcessLookupError:
            pass
        try:
            child.wait(timeout=seconds)
            # The parent may exit before a provider that ignores SIGTERM.
            try:
                os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            return
        except subprocess.TimeoutExpired:
            continue


def _xmltv_feed_count(task):
    from .models import XmltvFeed
    ids = (task.params or {}).get('feed_ids')
    if ids:
        return len(ids)
    if task.source:
        return 1
    return XmltvFeed.objects.filter(enabled=True).count()


def _task_timeout(task, opts, config):
    timeout = int(opts.get(
        task.kind + '_task_timeout_seconds',
        config.task_timeout_seconds,
    ))
    if task.kind == 'xmltv':
        count = _xmltv_feed_count(task)
        if count:
            concurrency = max(
                1, min(int(opts.get('source_concurrency') or 1), count)
            )
            per_feed = max(
                1, int(opts.get('xmltv_source_timeout_seconds') or 120)
            )
            waves = (count + concurrency - 1) // concurrency
            timeout = max(timeout, waves * per_feed + 300)
    return timeout


def _run_job(task, stopping):
    from .options import options
    config = get_config()
    opts = options(config)
    timeout = _task_timeout(task, opts, config)
    if task.kind == 'push':
        timeout = min(timeout, max(120, opts['git_push_timeout_seconds'] * 2 + 30))
    log_dir = DATA / 'tasks'
    log_dir.mkdir(exist_ok=True)
    with open(log_dir / f'{task.pk}.log', 'a', encoding='utf-8') as log:
        child = subprocess.Popen([sys.executable, '-m', 'web.task_runner', str(task.pk)],
                                 stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline = time.monotonic() + timeout
            reason = ''
            last_heartbeat = 0.0
            while child.poll() is None:
                current = time.monotonic()
                if current - last_heartbeat >= HEARTBEAT_INTERVAL:
                    heartbeat()
                    last_heartbeat = current
                cancelled = Task.objects.filter(pk=task.pk, cancel_requested=True).exists()
                if cancelled or stopping[0] or time.monotonic() > deadline:
                    reason = '已取消' if cancelled else ('工作进程停止，任务中断，可重新执行' if stopping[0] else f'任务超过 {timeout} 秒')
                    stop_child(child)
                    break
                time.sleep(0.5)
            task.refresh_from_db()
            if reason:
                task.status = 'cancelled' if cancelled else 'failed'
                task.summary = reason
            elif child.returncode != 0:
                task.status = 'failed'
                task.summary = f'执行异常（退出码 {child.returncode}），请查看日志。'
            elif task.status == 'running':
                task.status = 'success'
                task.summary = '执行完成，请查看日志及来源结果。'
            task.finished_at = timezone.now()
            task.save(update_fields=['status', 'summary', 'finished_at'])
        finally:
            if child.poll() is None:
                stop_child(child)


def _acquire_file_lock(name):
    if not name:
        return None
    stream = open(DATA / name, 'w')
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        stream.close()
        return None
    return stream


def _release_file_lock(stream):
    if stream is None:
        return
    try:
        fcntl.flock(stream, fcntl.LOCK_UN)
    finally:
        stream.close()


def lane_loop(kinds, stopping, lock_name=None):
    from .scheduling import completed
    while not stopping[0]:
        lock = None
        try:
            close_old_connections()
            lock = _acquire_file_lock(lock_name)
            if lock_name and lock is None:
                time.sleep(1)
                continue
            task = claim_next_task(kinds)
            if task is None:
                time.sleep(0.5)
                continue
            print(f'Start task #{task.pk}: {task.kind}', flush=True)
            run_job(task, stopping)
            completed(task)
            print(f'Finished task #{task.pk}', flush=True)
        except Exception as exc:
            print(f'Task lane error ({",".join(sorted(kinds))}): {exc}', flush=True)
            time.sleep(1)
        finally:
            _release_file_lock(lock)
            close_old_connections()


def worker():
    stopping = [False]
    def shutdown(_signum, _frame):
        stopping[0] = True
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    with open(DATA / 'worker.lock', 'w') as worker_lock:
        try:
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('已有工作进程使用此数据目录。')
        from .scheduling import tick, completed
        interrupted = list(Task.objects.filter(status='running'))
        interrupted_at = timezone.now()
        Task.objects.filter(status='running').update(status='failed', finished_at=interrupted_at, summary='工作进程曾中断，请重新执行。')
        for task in interrupted:
            completed(task, interrupted_at)
        from .catalog import queue_new_source_catalogs
        queue_new_source_catalogs()
        threads = []
        for name, kinds, lock_name in LANES:
            thread = threading.Thread(
                target=lane_loop,
                args=(kinds, stopping, lock_name),
                name=f'task-lane-{name}',
                daemon=False,
            )
            thread.start()
            threads.append(thread)
        last_empty_check = 0
        last_heartbeat = last_schedule = 0.0
        while not stopping[0]:
            try:
                current = time.monotonic()
                if current - last_heartbeat >= HEARTBEAT_INTERVAL:
                    heartbeat()
                    last_heartbeat = current
                if current - last_schedule >= SCHEDULE_INTERVAL:
                    close_old_connections()
                    tick()
                    last_schedule = current
                if time.monotonic() - last_empty_check >= 60:
                    from .empty_channels import evaluate
                    from .channel_failure_disable import evaluate as evaluate_failed_channels
                    evaluate()
                    evaluate_failed_channels()
                    last_empty_check = time.monotonic()
            except Exception as exc:
                print(f'Worker error: {exc}', flush=True)
            time.sleep(1)
        for thread in threads:
            thread.join(timeout=20)
