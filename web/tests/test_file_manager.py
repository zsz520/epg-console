import datetime
import base64
import json
import os
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from web import file_manager
from web.api_access import create_secret
from web.models import ApiAccessKey, Task
from web.runtime_config import get_config


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class FileManagerTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='epg-file-manager-test-'))
        self.addCleanup(lambda: shutil.rmtree(self.data, ignore_errors=True))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        for name in file_manager.MANAGED_ROOTS:
            (self.data / name).mkdir(parents=True, exist_ok=True)
        self.write('download/all.xml', b'<tv/>')
        self.write('tasks/1.log', b'first log')
        self.write('tasks/other.log', b'old log')
        self.write('backups/old.zip', b'old backup')
        self.write('cache/old.json', b'{}')
        self.write('cache/new.json', b'{}')
        self.write('cache/keep.txt', b'keep')
        self.write('secret-key', b'secret')
        self.write('admin-password.txt', b'password')
        self.write('epg.sqlite3', b'database')
        self.write('restore-pending.json', b'{}')
        self.write('postgres/data', b'database')
        self.write('staticfiles/app.css', b'css')

        admin = get_user_model().objects.create_superuser(
            'file-manager-admin', password='test',
        )
        self.client = Client()
        self.client.force_login(admin)
        config = get_config()
        config.options = {**(config.options or {}), 'debug_api_enabled': True}
        config.save()

    def write(self, relative, content):
        path = self.data / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_root_listing_shows_all_entries_and_marks_protected_paths(self):
        root = file_manager.list_directory('')
        self.assertIn('download', [row['path'] for row in root['directories']])
        self.assertIn('postgres', [row['path'] for row in root['directories']])
        self.assertIn('staticfiles', [row['path'] for row in root['directories']])
        self.assertIn('secret-key', [row['path'] for row in root['files']])
        download = next(row for row in root['directories'] if row['path'] == 'download')
        postgres = next(row for row in root['directories'] if row['path'] == 'postgres')
        self.assertTrue(download['managed'])
        self.assertTrue(download['editable'])
        self.assertTrue(postgres['protected'])
        self.assertFalse(postgres['editable'])
        listed = file_manager.list_directory('download')
        self.assertEqual([row['path'] for row in listed['files']], ['download/all.xml'])
        protected = file_manager.list_directory('staticfiles')
        self.assertTrue(protected['protected'])
        self.assertFalse(protected['editable'])
        for path in ('secret-key', 'admin-password.txt', 'restore-pending.json'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                file_manager.list_directory(path)
        with self.assertRaises(ValueError):
            file_manager.list_directory('../download')
        with self.assertRaises(ValueError):
            file_manager.list_directory('/etc')

    def test_symlinks_are_never_exposed_or_deleted(self):
        link = self.data / 'download' / 'escape'
        try:
            os.symlink(self.data / 'secret-key', link)
        except OSError:
            self.skipTest('当前环境不支持创建符号链接')
        listed = file_manager.list_directory('download')
        self.assertNotIn('download/escape', [row['path'] for row in listed['files']])
        with self.assertRaises(ValueError):
            file_manager.delete_files(['download/escape'], dry_run=True)
        self.assertTrue((self.data / 'secret-key').exists())

    def test_delete_requires_confirmation_and_dry_run_keeps_files(self):
        path = self.data / 'tasks' / 'other.log'
        preview = file_manager.delete_files(['tasks/other.log'], dry_run=True)
        self.assertEqual(preview['matched'], 1)
        self.assertTrue(path.exists())
        with self.assertRaises(ValueError):
            file_manager.delete_files(['tasks/other.log'])
        result = file_manager.delete_files(
            ['tasks/other.log'], confirm=True,
        )
        self.assertEqual(result['deleted'], 1)
        self.assertFalse(path.exists())

    def test_running_task_files_are_protected(self):
        Task.objects.create(kind='xml', status='running')
        result = file_manager.delete_files(
            ['download/all.xml'], confirm=True,
        )
        self.assertEqual(result['deleted'], 0)
        self.assertEqual(result['skipped'][0]['path'], 'download/all.xml')
        self.assertTrue((self.data / 'download' / 'all.xml').exists())

        running = Task.objects.create(kind='epg', status='running')
        running_log = self.write(f'tasks/{running.pk}.log', b'active')
        result = file_manager.delete_files(
            [f'tasks/{running.pk}.log', 'tasks/other.log'], confirm=True,
        )
        self.assertEqual(result['deleted'], 1)
        self.assertEqual(result['skipped'][0]['path'], f'tasks/{running.pk}.log')
        self.assertTrue(running_log.exists())

    def test_prune_supports_age_keep_latest_and_extensions(self):
        now = timezone.now()
        old = self.data / 'cache' / 'old.json'
        new = self.data / 'cache' / 'new.json'
        keep = self.data / 'cache' / 'keep.txt'
        os.utime(old, (now.timestamp() - 40 * 86400,) * 2)
        os.utime(new, (now.timestamp() - 1 * 86400,) * 2)
        os.utime(keep, (now.timestamp() - 80 * 86400,) * 2)
        preview = file_manager.prune_files(
            'cache', older_than_days=30, dry_run=True,
        )
        self.assertEqual(preview['matched'], 2)
        self.assertEqual(preview['planned'], 2)
        self.assertTrue(old.exists())
        result = file_manager.prune_files(
            'cache', keep_latest=1, extensions='.json', confirm=True,
        )
        self.assertEqual(result['deleted'], 1)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertTrue(keep.exists())

    def test_web_page_lists_and_deletes_files(self):
        response = self.client.get('/admin/files/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '文件管理')
        self.assertContains(response, '导出文件')
        self.assertContains(response, 'secret-key')
        self.assertContains(response, '受保护')
        response = self.client.get('/admin/files/?path=download')
        self.assertContains(response, 'all.xml')
        response = self.client.post(
            '/admin/files/?path=download',
            {'action': 'delete', 'paths': ['download/all.xml']},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse((self.data / 'download' / 'all.xml').exists())

    def test_file_crud_edit_upload_and_download(self):
        created = file_manager.create_directory('download', 'sub')
        self.assertEqual(created['path'], 'download/sub')
        file_manager.write_text(
            'download/sub/note.txt', '第一行\n第二行', create=True,
        )
        self.assertEqual(
            file_manager.read_text('download/sub/note.txt')['content'],
            '第一行\n第二行',
        )
        renamed = file_manager.rename_path(
            'download/sub/note.txt', 'renamed.txt',
        )
        self.assertEqual(renamed['path'], 'download/sub/renamed.txt')
        upload = SimpleUploadedFile('upload.txt', b'uploaded')
        uploaded = file_manager.upload_files('download', [upload])
        self.assertEqual(uploaded[0]['path'], 'download/upload.txt')
        self.assertEqual(
            (self.data / 'download' / 'upload.txt').read_bytes(), b'uploaded',
        )
        with self.assertRaises(ValueError):
            file_manager.upload_files(
                'download', [SimpleUploadedFile('upload.txt', b'new')],
            )
        file_manager.upload_files(
            'download', [SimpleUploadedFile('upload.txt', b'new')],
            overwrite=True,
        )
        self.assertEqual(
            (self.data / 'download' / 'upload.txt').read_bytes(), b'new',
        )
        self.assertEqual(
            file_manager.download_path('download/upload.txt').name,
            'upload.txt',
        )
        result = file_manager.delete_paths(
            ['download/sub'], confirm=True, recursive=True,
        )
        self.assertEqual(result['deleted'], 1)
        self.assertFalse((self.data / 'download' / 'sub').exists())

    def test_protected_files_are_read_only(self):
        for path in ('secret-key', 'postgres/data', 'staticfiles/app.css'):
            with self.subTest(path=path):
                result = file_manager.delete_paths([path], confirm=True)
                self.assertEqual(result['deleted'], 0)
                self.assertTrue((self.data / path).exists())
                with self.assertRaises(ValueError):
                    file_manager.read_text(path)
                with self.assertRaises(ValueError):
                    file_manager.write_text(path, 'changed')
                with self.assertRaises(ValueError):
                    file_manager.download_path(path)
                with self.assertRaises(ValueError):
                    file_manager.rename_path(path, 'renamed')
        self.assertEqual(
            self.client.get('/admin/files/download/?path=secret-key').status_code,
            404,
        )

    def test_edit_download_and_management_web_actions(self):
        response = self.client.get('/admin/files/edit/?path=download/all.xml')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '&lt;tv/&gt;', html=False)
        self.assertContains(response, 'class="file-editor"', html=False)
        self.assertContains(response, 'rows="28"', html=False)
        self.assertLess(
            response.content.index(b'console/design.css'),
            response.content.index(b'console/files.css'),
        )
        response = self.client.post(
            '/admin/files/edit/',
            {'path': 'download/all.xml', 'content': '<tv>changed</tv>'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            (self.data / 'download' / 'all.xml').read_text(),
            '<tv>changed</tv>',
        )
        download = self.client.get('/admin/files/download/?path=download/all.xml')
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b''.join(download.streaming_content), b'<tv>changed</tv>')
        response = self.client.post(
            '/admin/files/?path=download',
            {'action': 'mkdir', 'path': 'download', 'name': 'newdir'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue((self.data / 'download' / 'newdir').is_dir())
        response = self.client.post(
            '/admin/files/?path=download',
            {'action': 'upload', 'path': 'download',
             'files': SimpleUploadedFile('web-upload.txt', b'web')},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            (self.data / 'download' / 'web-upload.txt').read_bytes(), b'web',
        )

    def test_web_prune_preview_and_apply(self):
        response = self.client.post(
            '/admin/files/?path=cache',
            {'action': 'prune-preview', 'path': 'cache', 'keep_latest': '1'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '确认清理')
        token = response.context['prune_token']
        self.assertTrue((self.data / 'cache' / 'old.json').exists())
        response = self.client.post(
            '/admin/files/?path=cache',
            {'action': 'prune-apply', 'token': token, 'confirmed': 'on'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse((self.data / 'cache' / 'old.json').exists())

    def test_ai_listing_and_management_api(self):
        debug_key = ApiAccessKey.objects.create(
            name='files-debug', allow_diyp=False, allow_debug=True,
        )
        debug_secret = create_secret(debug_key)
        debug_key.save()
        write_key = ApiAccessKey.objects.create(
            name='files-write', allow_diyp=False, allow_write=True,
        )
        write_secret = create_secret(write_key)
        write_key.save()

        listing = self.client.get(
            '/api/ai/files/?path=download', HTTP_X_API_KEY=debug_secret,
        )
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.json()['results'][0]['path'], 'download/all.xml')
        root_listing = self.client.get(
            '/api/ai/files/', HTTP_X_API_KEY=debug_secret,
        )
        self.assertEqual(root_listing.status_code, 200)
        self.assertIn(
            'postgres',
            [item['path'] for item in root_listing.json()['directories']],
        )
        self.assertIn(
            'secret-key',
            [item['path'] for item in root_listing.json()['results']],
        )
        self.assertEqual(
            self.client.get(
                '/api/ai/files/?path=secret-key', HTTP_X_API_KEY=debug_secret,
            ).status_code,
            400,
        )
        response = self.client.post(
            '/api/ai/manage/files/',
            data=json.dumps({'action': 'list', 'path': 'download'}),
            content_type='application/json',
            HTTP_X_API_KEY=write_secret,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'][0]['path'], 'download/all.xml')
        preview = self.client.post(
            '/api/ai/manage/files/',
            data=json.dumps({
                'action': 'delete', 'paths': ['download/all.xml'],
                'dry_run': True,
            }),
            content_type='application/json',
            HTTP_X_API_KEY=write_secret,
        )
        self.assertEqual(preview.status_code, 200)
        self.assertTrue((self.data / 'download' / 'all.xml').exists())
        prune = self.client.post(
            '/api/ai/manage/files/',
            data=json.dumps({
                'action': 'prune', 'path': 'cache',
                'keep_latest': 1, 'dry_run': True,
            }),
            content_type='application/json',
            HTTP_X_API_KEY=write_secret,
        )
        self.assertEqual(prune.status_code, 200)
        self.assertGreater(prune.json()['planned'], 0)
        denied = self.client.post(
            '/api/ai/manage/files/',
            data=json.dumps({
                'action': 'delete', 'paths': ['download/all.xml'],
                'confirm': True,
            }),
            content_type='application/json',
            HTTP_X_API_KEY=debug_secret,
        )
        self.assertEqual(denied.status_code, 401)
        deleted = self.client.post(
            '/api/ai/manage/files/',
            data=json.dumps({
                'action': 'delete', 'paths': ['download/all.xml'],
                'confirm': True,
            }),
            content_type='application/json',
            HTTP_X_API_KEY=write_secret,
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json()['deleted'], 1)

    def test_ai_file_write_read_upload_and_directory_actions(self):
        key = ApiAccessKey.objects.create(
            name='files-write-crud', allow_diyp=False, allow_write=True,
        )
        secret = create_secret(key)
        key.save()
        headers = {'HTTP_X_API_KEY': secret}

        def post(payload):
            return self.client.post(
                '/api/ai/manage/files/',
                data=json.dumps(payload),
                content_type='application/json',
                **headers,
            )

        self.assertEqual(
            post({'action': 'mkdir', 'path': 'download', 'name': 'api-dir',
                  'confirm': True}).status_code,
            200,
        )
        self.assertEqual(
            post({'action': 'write', 'path': 'download/api-dir/a.txt',
                  'content': 'hello', 'confirm': True}).status_code,
            200,
        )
        read = post({'action': 'read', 'path': 'download/api-dir/a.txt'})
        self.assertEqual(read.status_code, 200)
        self.assertEqual(read.json()['content'], 'hello')
        self.assertEqual(
            post({'action': 'rename', 'path': 'download/api-dir/a.txt',
                  'name': 'b.txt', 'confirm': True}).status_code,
            200,
        )
        uploaded = post({
            'action': 'upload', 'path': 'download/api-dir',
            'files': [{
                'name': 'c.txt',
                'content_base64': base64.b64encode(b'base64').decode(),
            }],
            'confirm': True,
        })
        self.assertEqual(uploaded.status_code, 200)
        self.assertEqual(
            (self.data / 'download' / 'api-dir' / 'c.txt').read_bytes(),
            b'base64',
        )
        deleted = post({
            'action': 'delete', 'paths': ['download/api-dir'],
            'recursive': True, 'confirm': True,
        })
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json()['deleted'], 1)
