"""Retry complete SQLite write operations after a rolled-back busy transaction."""
from functools import wraps
from contextlib import contextmanager
import sqlite3
import time

from django.db import connection, OperationalError, transaction


@contextmanager
def write_transaction():
    """Reserve SQLite's writer before reads, scoped to these short write paths.

    Other transactions retain their existing mode and lock ordering (in
    particular, scheduling/enqueue transactions also acquire filesystem locks).
    """
    scoped = connection.vendor == 'sqlite' and not connection.in_atomic_block
    if scoped:
        connection.ensure_connection()
        previous = connection.transaction_mode
        connection.transaction_mode = 'IMMEDIATE'
    try:
        with transaction.atomic():
            yield
    finally:
        if scoped:
            connection.transaction_mode = previous


def retry_sqlite_busy(function):
    @wraps(function)
    def execute(*args, **kwargs):
        for attempt in range(4):
            try:
                return function(*args, **kwargs)
            except OperationalError as exc:
                cause = exc.__cause__
                code = getattr(cause, 'sqlite_errorcode', 0) & 0xff
                busy = code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or str(exc).lower() in (
                    'database is locked', 'database table is locked')
                # Never replay part of a caller-owned transaction or other DB errors.
                if connection.vendor != 'sqlite' or connection.in_atomic_block or not busy or attempt == 3:
                    raise
                time.sleep(0.1 * 2 ** attempt)
    return execute
