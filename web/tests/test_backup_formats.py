import hashlib
import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

from django.db import connection
from django.test import SimpleTestCase, override_settings

from web.backups import stage_restore


class Upload:
    def __init__(self, payload):
        self.payload = payload

    def chunks(self):
        yield self.payload


class BackupFormatTests(SimpleTestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='backup-format-'))
        self.addCleanup(shutil.rmtree, self.data, True)
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.user = SimpleNamespace(pk=1)

    def archive(self, manifest, files):
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr(
                'manifest.json',
                json.dumps(manifest, ensure_ascii=False),
            )
            for name, payload in files.items():
                archive.writestr(name, payload)
        return output.getvalue()

    def current_manifest(self, files):
        if connection.vendor == 'postgresql':
            return {
                'format': 2,
                'database_vendor': 'postgresql',
                'files': files,
            }
        return {'format': 1, 'files': files}

    def test_archive_for_other_database_is_rejected(self):
        payload = b'not a valid database archive'
        digest = hashlib.sha256(payload).hexdigest()
        if connection.vendor == 'postgresql':
            manifest = {'format': 1, 'files': {'epg.sqlite3': digest}}
            files = {'epg.sqlite3': payload}
        else:
            manifest = {
                'format': 2,
                'database_vendor': 'postgresql',
                'files': {'database.dump': digest},
            }
            files = {'database.dump': payload}
        upload = Upload(self.archive(manifest, files))

        with self.assertRaisesRegex(ValueError, '数据库类型'):
            stage_restore(upload, self.user)

    def test_archive_with_both_database_files_is_rejected(self):
        sqlite_payload = b'not a sqlite database'
        postgres_payload = b'not a postgres archive'
        files = {
            'epg.sqlite3': sqlite_payload,
            'database.dump': postgres_payload,
        }
        upload = Upload(self.archive(self.current_manifest({
            name: hashlib.sha256(payload).hexdigest()
            for name, payload in files.items()
        }), files))

        with self.assertRaisesRegex(ValueError, '数据库文件'):
            stage_restore(upload, self.user)

    def test_archive_path_traversal_is_rejected(self):
        payload = b'escape'
        database = (
            'database.dump'
            if connection.vendor == 'postgresql'
            else 'epg.sqlite3'
        )
        files = {
            database: b'valid database placeholder',
            '../escape': payload,
        }
        upload = Upload(self.archive(self.current_manifest({
            name: hashlib.sha256(value).hexdigest()
            for name, value in files.items()
        }), files))

        with self.assertRaises(ValueError):
            stage_restore(upload, self.user)
