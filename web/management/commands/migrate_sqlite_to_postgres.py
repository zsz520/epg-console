from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from web.datamigration import migrate_sqlite_to_postgres


class Command(BaseCommand):
    help = '将现有 SQLite 数据库迁移到当前配置的 PostgreSQL 数据库。'

    def add_arguments(self, parser):
        parser.add_argument(
            'source',
            nargs='?',
            default='/data/epg.sqlite3',
            help='SQLite 数据库路径，默认 /data/epg.sqlite3。',
        )
        parser.add_argument(
            '--replace',
            action='store_true',
            help='目标 PostgreSQL 已有数据时允许覆盖。',
        )

    def handle(self, *args, **options):
        try:
            counts = migrate_sqlite_to_postgres(
                Path(options['source']),
                replace=options['replace'],
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                '迁移完成：'
                f"频道 {counts['web.channel']}，"
                f"节目 {counts['web.epg']}，"
                f"账号 {counts['auth.user']}。"
            )
        )
