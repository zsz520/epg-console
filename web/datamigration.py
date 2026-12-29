"""Copy an existing SQLite database into the configured PostgreSQL database."""
import contextlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.color import no_style
from django.db import connection, transaction


def source_counts(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('找不到待迁移的 SQLite 数据库。')
    with contextlib.closing(sqlite3.connect(
        path.as_uri() + '?mode=ro', uri=True,
    )) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        tables = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        required = {
            'web_channel', 'web_epg', 'web_runtimeconfig', 'web_task',
            'web_xmltvfeed', 'auth_user',
        }
        if not required.issubset(tables):
            raise ValueError('SQLite 数据库不是完整的 EPG Console 数据。')
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite 数据库完整性检查失败。')
        return {
            'web.channel': db.execute('SELECT count(*) FROM web_channel').fetchone()[0],
            'web.epg': db.execute('SELECT count(*) FROM web_epg').fetchone()[0],
            'auth.user': db.execute('SELECT count(*) FROM auth_user').fetchone()[0],
        }


def _prepare_sqlite_copy(source, directory):
    """Upgrade a disposable copy so an old installation can be exported safely."""
    work = Path(directory) / 'source.sqlite3'
    with contextlib.closing(sqlite3.connect(
        source.resolve().as_uri() + '?mode=ro', uri=True,
    )) as original, contextlib.closing(sqlite3.connect(work)) as copy:
        original.backup(copy)
        copy.execute('PRAGMA journal_mode=DELETE')
        copy.commit()
    env = os.environ.copy()
    for name in list(env):
        if name in ('EPG_DATABASE_URL', 'DATABASE_URL') or name.startswith('EPG_DB_'):
            env.pop(name, None)
    env['EPG_DATABASE_PATH'] = str(work)
    env['DJANGO_SETTINGS_MODULE'] = 'epg.settings'
    env['DJANGO_SECRET_KEY'] = settings.SECRET_KEY
    command = [
        sys.executable,
        str(Path(settings.BASE_DIR) / 'manage.py'),
        'migrate',
        '--noinput',
        '--verbosity',
        '0',
    ]
    result = subprocess.run(
        command,
        cwd=settings.BASE_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(
            '升级 SQLite 临时副本失败：' +
            (result.stderr.strip()[-500:] or '未知错误')
        )
    return work


def _sqlite_tables(path):
    with contextlib.closing(sqlite3.connect(
        Path(path).resolve().as_uri() + '?mode=ro', uri=True,
    )) as db:
        return {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }


def _sqlite_columns(db, table):
    return {
        row[1] for row in db.execute(
            'PRAGMA table_info("' + table.replace('"', '""') + '")'
        )
    }


def _postgres_columns(cursor, table):
    cursor.execute(
        """
        SELECT column_name,data_type
        FROM information_schema.columns
        WHERE table_schema='public' AND table_name=%s
        ORDER BY ordinal_position
        """,
        [table],
    )
    return list(cursor.fetchall())


def _table_specs(sqlite_path):
    target_tables = set(connection.introspection.table_names())
    target_tables.discard('django_migrations')
    source_tables = _sqlite_tables(sqlite_path)
    missing = target_tables - source_tables
    if missing:
        raise ValueError(
            'SQLite 数据库缺少当前程序所需的数据表：' +
            '、'.join(sorted(missing)[:8]) + '。'
        )
    specs = []
    with contextlib.closing(sqlite3.connect(
        Path(sqlite_path).resolve().as_uri() + '?mode=ro', uri=True,
    )) as db, connection.cursor() as cursor:
        for table in sorted(target_tables):
            target_columns = _postgres_columns(cursor, table)
            source_columns = _sqlite_columns(db, table)
            names = [row[0] for row in target_columns]
            if set(names) != source_columns:
                raise ValueError(f'SQLite 表结构与当前程序不一致：{table}。')
            specs.append((table, target_columns))
    return specs


def _sqlite_table_counts(path, tables):
    with contextlib.closing(sqlite3.connect(
        Path(path).resolve().as_uri() + '?mode=ro', uri=True,
    )) as db:
        return {
            table: db.execute(
                'SELECT count(*) FROM "' + table.replace('"', '""') + '"'  # nosec B608
            ).fetchone()[0]
            for table in tables
        }


def _adapted(value, data_type):
    if value is None:
        return None
    if data_type == 'boolean':
        return bool(value)
    return value


def _reset_sequences():
    statements = connection.ops.sequence_reset_sql(no_style(), apps.get_models())
    with connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)


def _target_has_data():
    tables = set(connection.introspection.table_names())
    if 'auth_user' in tables and get_user_model().objects.exists():
        return True
    for model in apps.get_app_config('web').get_models():
        if model._meta.db_table in tables and model.objects.exists():
            return True
    return False


def current_counts():
    from .models import Channel, Epg
    return {
        'web.channel': Channel.objects.count(),
        'web.epg': Epg.objects.count(),
        'auth.user': get_user_model().objects.count(),
    }


def target_has_data():
    return _target_has_data()


def migrate_sqlite_to_postgres(source, *, replace=False):
    if connection.vendor != 'postgresql':
        raise ValueError('当前项目没有连接到 PostgreSQL。')
    if 'web_channel' not in connection.introspection.table_names():
        call_command('migrate', interactive=False, verbosity=0)
    source = Path(source).resolve()
    expected = source_counts(source)
    if not replace and _target_has_data():
        raise ValueError('目标 PostgreSQL 已有数据；确认覆盖请显式使用 --replace。')
    with tempfile.TemporaryDirectory(prefix='epg-postgres-migration-') as directory:
        migrated = _prepare_sqlite_copy(source, directory)
        if source_counts(migrated) != expected:
            raise ValueError('SQLite 升级前后记录数不一致，已停止迁移。')
        specs = _table_specs(migrated)
        table_names = [table for table, _ in specs]
        expected_tables = _sqlite_table_counts(migrated, table_names)
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TIME ZONE 'UTC'")
                quoted = ','.join(connection.ops.quote_name(table) for table in table_names)
                cursor.execute('TRUNCATE ' + quoted + ' RESTART IDENTITY CASCADE')
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
            with contextlib.closing(sqlite3.connect(
                migrated.as_uri() + '?mode=ro', uri=True,
            )) as sqlite_db, connection.cursor() as cursor:
                raw = getattr(cursor, 'cursor', cursor)
                for table, columns in specs:
                    names = [row[0] for row in columns]
                    quoted_columns = ','.join(
                        connection.ops.quote_name(name) for name in names
                    )
                    quoted_table = connection.ops.quote_name(table)
                    # Table and column names come from database introspection and are quoted.
                    select = 'SELECT ' + ','.join(  # nosec B608
                        '"' + name.replace('"', '""') + '"' for name in names
                    ) + ' FROM "' + table.replace('"', '""') + '"'
                    with raw.copy(
                        f'COPY {quoted_table} ({quoted_columns}) FROM STDIN'
                    ) as copy:
                        for row in sqlite_db.execute(select):
                            copy.write_row(tuple(
                                _adapted(value, columns[index][1])
                                for index, value in enumerate(row)
                            ))
            with connection.cursor() as cursor:
                actual_tables = {}
                for table in table_names:
                    quoted_table = connection.ops.quote_name(table)
                    cursor.execute('SELECT count(*) FROM ' + quoted_table)  # nosec B608
                    actual_tables[table] = cursor.fetchone()[0]
                if actual_tables != expected_tables:
                    changed = [
                        table for table in table_names
                        if actual_tables[table] != expected_tables[table]
                    ]
                    raise RuntimeError(
                        '迁移后数据表记录数不一致：' + '、'.join(changed[:8]) + '。'
                    )
            _reset_sequences()
    actual = current_counts()
    if actual != expected:
        raise RuntimeError(
            f'迁移后记录数不一致：期望 {expected}，实际 {actual}。'
        )
    return expected
