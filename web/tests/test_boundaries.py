import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import time
from unittest.mock import Mock, patch

from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from web.models import Task, XmltvFeed
from web.runtime_config import get_config


class BoundaryTests(TestCase):
    def setUp(self):
        self.config = get_config()
        self.config.options = {}
        self.config.save()

    def test_enqueue_keeps_the_callers_database_transaction(self):
        from web.tasks import enqueue
        with tempfile.TemporaryDirectory() as folder, \
                patch('web.tasks.DATA', Path(folder)), \
                patch('web.tasks.close_old_connections') as close:
            with transaction.atomic():
                task, created = enqueue('xml')
                self.assertTrue(created)
                self.assertTrue(Task.objects.filter(pk=task.pk).exists())
            close.assert_not_called()

    def test_preview_cache_separates_channel_names(self):
        from web.preview import preview

        def fetch(params, **kwargs):
            return {'status': 'success', 'programmes': [{'title': params['name']}], 'count': 1}

        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder), \
                patch('web.preview.run_preview', side_effect=fetch) as operation:
            first = preview('cctv', 'cctv1', 'first-name')
            second = preview('cctv', 'cctv1', 'second-name')
            self.assertEqual(first['programmes'][0]['title'], 'first-name')
            self.assertEqual(second['programmes'][0]['title'], 'second-name')
            self.assertEqual(operation.call_count, 2)

    def test_preview_survives_cache_write_failure(self):
        from web.preview import preview
        result = {'status': 'success', 'programmes': [], 'count': 0}
        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder), \
                patch('web.preview.run_preview', return_value=result), \
                patch('web.preview.os.replace', side_effect=PermissionError('disk not writable')):
            response = preview('cctv', 'cctv1', 'cache-write-test')
            self.assertEqual(response['status'], 'success')
            self.assertIn('缓存', response['warning'])
            self.assertFalse(list((Path(folder) / 'source-previews').glob('*.tmp')))

    def preview_response(self, result):
        from web.preview_runner import main
        params = {'source': 'cctv', 'identifier': 'cctv1', 'date': timezone.localdate().isoformat()}
        output = io.StringIO()
        with patch('sys.stdin', io.StringIO(json.dumps(params))), \
                patch('crawl.spiders.epg_func', return_value=result), contextlib.redirect_stdout(output):
            main()
        return json.loads(output.getvalue())

    def test_preview_reports_network_and_auth_failures_as_errors(self):
        for message in ('连接超时', 'HTTP 403：网站拒绝访问', '主来源未配置'):
            with self.subTest(message=message):
                result = self.preview_response({'epgs': [], 'success': 0, 'msg': message})
                self.assertEqual(result['status'], 'error')
                self.assertEqual(result['message'], message)
        result = self.preview_response({'epgs': [], 'success': 0, 'empty_confirmed': True, 'msg': '暂无节目'})
        self.assertEqual(result['status'], 'empty')

    def test_preview_timeout_handles_an_already_exited_process(self):
        from web.preview import run_preview
        process = Mock()
        process.communicate.side_effect = [subprocess.TimeoutExpired('preview', 1), ('', '')]
        with patch('web.preview.subprocess.Popen', return_value=process), \
                patch('web.preview.os.killpg', side_effect=ProcessLookupError):
            result = run_preview({'source': 'cctv'}, timeout=1)
        self.assertEqual(result['status'], 'timeout')
        self.assertEqual(process.communicate.call_count, 2)

    def test_cleanup_skips_files_removed_after_preview(self):
        from web.maintenance import execute
        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder):
            path = Path(folder) / 'gone.log'
            path.write_text('old log')
            stat = path.stat()
            plan = [{'path': path.name, 'size': stat.st_size, 'mtime': stat.st_mtime_ns}]

            def candidates():
                path.unlink()
                return plan

            with patch('web.maintenance.candidates', side_effect=candidates):
                files, _ = execute(plan, timezone.now().isoformat())
            self.assertEqual(files, 0)

    def test_xmltv_download_retries_invalid_single_path_candidate(self):
        from web.xmltv import InvalidCandidate, download
        calls = 0
        validations = 0

        def fetch(url, destination, user_agent=''):
            nonlocal calls
            calls += 1
            Path(destination).write_bytes(b'<tv/>')

        def validate():
            nonlocal validations
            validations += 1
            if validations == 1:
                raise InvalidCandidate('响应不是完整有效的 XML')

        with tempfile.TemporaryDirectory() as folder, \
                patch('crawl.source_env.scope',
                      return_value=contextlib.nullcontext({'proxies': []})), \
                patch('web.options.options', return_value={
                    'retries': 3, 'retry_delay_seconds': 0,
                }), \
                patch('web.xmltv._download', side_effect=fetch):
            download(
                'https://example.test/feed.xml',
                Path(folder) / 'feed.xml',
                validate=validate,
            )
        self.assertEqual(calls, 2)
        self.assertEqual(validations, 2)

    def test_data_permissions_leave_database_and_redis_directories_untouched(self):
        if not hasattr(os, 'geteuid') or os.geteuid() != 0:
            self.skipTest('需要 root 权限验证 data 权限初始化')
        from docker.permissions import APP_GID, prepare_data_permissions

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            before = {}
            for directory, nested_name, marker_name, content in (
                ('postgres', 'base', 'PG_VERSION', '17'),
                ('redis', 'appendonlydir', 'appendonly.aof', 'redis'),
            ):
                owned = root / directory
                nested = owned / nested_name
                nested.mkdir(parents=True)
                marker = nested / marker_name
                marker.write_text(content)
                os.chmod(owned, 0o700)
                os.chmod(nested, 0o700)
                os.chmod(marker, 0o600)
                for path in (owned, nested, marker):
                    before[path] = (
                        path.stat().st_uid,
                        path.stat().st_gid,
                        stat.S_IMODE(path.stat().st_mode),
                    )
            logo = root / 'logo'
            logo.mkdir()
            logo_file = logo / 'test.png'
            logo_file.write_bytes(b'png')
            os.chmod(logo_file, 0o600)

            prepare_data_permissions(root)

            for path, expected in before.items():
                self.assertEqual(
                    (path.stat().st_uid, path.stat().st_gid, stat.S_IMODE(path.stat().st_mode)),
                    expected,
                )
            self.assertEqual(logo_file.stat().st_gid, APP_GID)
            self.assertTrue(stat.S_IMODE(logo_file.stat().st_mode) & stat.S_IWGRP)

    def test_one_incomplete_xmltv_result_does_not_abort_other_feeds(self):
        from web.xmltv import refresh_feeds_for_task
        first = XmltvFeed.objects.create(name='first', url='https://example.test/a.xml')
        XmltvFeed.objects.create(name='second', url='https://example.test/b.xml')
        task = Task.objects.create(kind='xmltv')

        def execute(command, **kwargs):
            result = {'status': 'failed'} if command[-2] == str(first.pk) else {'status': 'success'}
            Path(command[-1]).write_text(json.dumps(result))
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder), \
                patch('subprocess.run', side_effect=execute):
            results = refresh_feeds_for_task(task)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]['status'], 'failed')
        self.assertTrue(results[0]['error'])
        self.assertEqual(results[1]['status'], 'success')

    def test_xmltv_feeds_run_concurrently_and_keep_order(self):
        from web.xmltv import refresh_feeds_for_task
        first = XmltvFeed.objects.create(name='first', url='https://example.test/a.xml')
        second = XmltvFeed.objects.create(name='second', url='https://example.test/b.xml')
        task = Task.objects.create(kind='xmltv')
        barrier = threading.Barrier(2)

        def execute(command, **kwargs):
            barrier.wait(timeout=3)
            feed_id = int(command[-2])
            if feed_id == second.pk:
                time.sleep(0.05)
            Path(command[-1]).write_text(json.dumps({
                'feed_id': feed_id,
                'status': 'success',
                'channels': 1,
                'programmes': 1,
            }))
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder), \
                patch('subprocess.run', side_effect=execute):
            results = refresh_feeds_for_task(task)
        self.assertEqual([item['feed_id'] for item in results], [first.pk, second.pk])
        self.assertTrue(all(item['status'] == 'success' for item in results))

    def test_xmltv_distinguishes_empty_day_invalid_channel_and_stale_snapshot(self):
        from web.xmltv import build_index, get_programmes, identifier
        from web.empty_channels import is_empty_result
        feed = XmltvFeed.objects.create(name='indexed', url='https://example.test/indexed.xml')
        feed.snapshot = str(feed.pk) + '-' + 'a' * 32
        feed.save()
        yesterday = timezone.localdate() - datetime.timedelta(days=1)
        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder):
            root = Path(folder) / 'xmltv' / feed.snapshot
            root.mkdir(parents=True)
            xml = root / 'source.xml'
            xml.write_text(f'<tv><channel id="one"><display-name>one</display-name></channel>'
                           f'<programme channel="one" start="{yesterday:%Y%m%d}100000 +0800" '
                           f'stop="{yesterday:%Y%m%d}110000 +0800"><title>programme</title></programme></tv>')
            build_index(xml, root / 'index.sqlite3', feed.pk)
            value = identifier(feed.pk, 'one')
            result = get_programmes(Mock(pk=0), value, timezone.localdate())
            self.assertTrue(is_empty_result(result))
            self.assertEqual(self.preview_response(result)['status'], 'empty')
            with self.assertRaises(ValueError):
                get_programmes(Mock(pk=0), identifier(feed.pk, 'missing'), timezone.localdate())
            feed.last_error = '下载超时'
            feed.save()
            result = get_programmes(Mock(pk=0), value, timezone.localdate())
            self.assertFalse(is_empty_result(result))
            self.assertEqual(self.preview_response(result)['status'], 'error')

    def test_channel_import_rejects_fractional_and_infinite_numbers(self):
        from web.channel_transfer import validate_rows
        base = {'name': 'import-test', 'tvg_name': 'import-test', 'tvg_id': 'import-test',
                'sort': '测试', 'source': 'cctv', 'channel_id': '<cctv:cctv1>'}
        for field in ('has_epg', 'ineed', 'recrawl', 'sort_order'):
            for value in (1.9, float('inf')):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    validate_rows([{**base, field: value}], 'merge')
