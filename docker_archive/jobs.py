"""Bounded, serialized launches of the original command-line entry point."""
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading


def run(kind='crawl', extra=()):
    if os.geteuid() == 0:
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
    with Path('/data/.job.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Another original EPG job is active; skipping this launch.', flush=True)
            return 0
        command = [sys.executable, 'main.py']
        if kind == 'catalog':
            command.append('-channel')
        elif kind == 'generate':
            command = [sys.executable, '-m', 'docker_archive.generate']
        command.extend(extra)
        active = subprocess.Popen(command, start_new_session=True)

        def shutdown(signum, frame):
            if active.poll() is None:
                os.killpg(active.pid, signum)
            handler = previous.get(signum)
            if callable(handler):
                handler(signum, frame)

        previous = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, shutdown)
        try:
            try:
                return active.wait(timeout=max(30, int(os.getenv('CRAWL_TIMEOUT_SECONDS', '3600'))))
            except subprocess.TimeoutExpired:
                print('Original EPG job reached its time limit.', flush=True)
                os.killpg(active.pid, signal.SIGTERM)
                try:
                    active.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(active.pid, signal.SIGKILL)
                    active.wait()
                return 124
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def schedule():
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    interval = max(60, int(os.getenv('CRAWL_INTERVAL_SECONDS', '21600')))
    while not stop.is_set():
        print('Starting the original EPG crawler.', flush=True)
        code = run()
        print(f'Original crawler exited {code}; next run in {interval}s.', flush=True)
        stop.wait(interval)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'scheduler':
        schedule()
    else:
        raise SystemExit(run(sys.argv[1] if len(sys.argv) > 1 else 'crawl', sys.argv[2:]))
