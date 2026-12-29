import datetime
import json
import os
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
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

    def test_listing_is_limited_to_managed_roots_and_hides_protected_files(self):
        root = file_manager.list_directory('')
        self.assertEqual(
            [row['path'] for row in root['directories']],
            list(file_manager.MANAGED_ROOTS),
        )
        self.assertEqual(root['files'], [])
        listed = file_manager.list_directory('download')
        self.assertEqual([row['path'] for row in listed['files']], ['download/all.xml'])
        for path in ('secret-key', 'admin-password.txt', 'postgres', 'staticfiles', 'restore-pending.json'):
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
        self.assertNotContains(response, 'secret-key')
        response = self.client.get('/admin/files/?path=download')
        self.assertContains(response, 'all.xml')
        response = self.client.post(
            '/admin/files/?path=download',
            {'action': 'delete', 'paths': ['download/all.xml']},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse((self.data / 'download' / 'all.xml').exists())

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
