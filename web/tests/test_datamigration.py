import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from web import datamigration


class DatamigrationSourceTests(SimpleTestCase):
    def make_database(self, directory):
        path = Path(directory) / 'source.sqlite3'
        with sqlite3.connect(path) as db:
            for table in (
                'web_channel', 'web_epg', 'web_runtimeconfig',
                'web_task', 'web_xmltvfeed', 'auth_user',
            ):
                db.execute(f'CREATE TABLE {table} (id integer)')
            db.execute('INSERT INTO web_channel VALUES (1)')
            db.execute('INSERT INTO web_channel VALUES (2)')
            db.execute('INSERT INTO web_epg VALUES (1)')
            db.execute('INSERT INTO auth_user VALUES (1)')
        return path

    def test_source_counts_and_integrity_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_database(directory)
            self.assertEqual(datamigration.source_counts(path), {
                'web.channel': 2,
                'web.epg': 1,
                'auth.user': 1,
            })

    def test_incomplete_source_database_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'incomplete.sqlite3'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE web_channel (id integer)')
            with self.assertRaisesRegex(ValueError, '不是完整的'):
                datamigration.source_counts(path)

    def test_boolean_values_are_adapted_for_postgresql_copy(self):
        self.assertIs(datamigration._adapted(1, 'boolean'), True)
        self.assertIs(datamigration._adapted(0, 'boolean'), False)
        self.assertIsNone(datamigration._adapted(None, 'boolean'))
        self.assertEqual(datamigration._adapted('value', 'text'), 'value')

    def test_migration_requires_a_postgresql_target_connection(self):
        with patch.object(datamigration, 'connection', SimpleNamespace(vendor='sqlite')):
            with self.assertRaisesRegex(ValueError, 'PostgreSQL'):
                datamigration.migrate_sqlite_to_postgres(Path('/unused.sqlite3'))
