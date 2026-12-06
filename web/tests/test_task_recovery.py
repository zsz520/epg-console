import datetime
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone

from web.models import Channel, CrawlFailure, Epg, Task
from web.runtime_config import get_config


class TaskRecoveryTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.config = get_config()
        self.config.options = {'crawl_days': 1, 'fetch_previous_day': False}
        self.config.save()
        self.channels = [Channel.objects.create(
            name=f'recovery-{i}', tvg_name=f'recovery-{i}', tvg_id=f'recovery-{i}',
            sort='测试', source='cctv', channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        ) for i in range(2)]

    def result(self, channel):
        start = timezone.make_aware(datetime.datetime.combine(self.today, datetime.time(12)))
        return {'source': 'cctv', 'epgs': [{
            'channel_id': channel.pk, 'program_date': self.today,
            'starttime': start, 'endtime': start + datetime.timedelta(hours=1),
            'title': 'recovered', 'desc': '',
        }]}

    def retry_task(self):
        rows = [CrawlFailure.objects.create(channel=channel, program_date=self.today)
                for channel in self.channels]
        return Task.objects.create(kind='retry', params={'failure_ids': [row.pk for row in rows]})

    def run_retry(self, task, fetch):
        from web.failures import run
        with patch('crawl.crawl.get_epg', side_effect=fetch), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'):
            run(task)
        task.refresh_from_db()

    def test_retry_continues_when_failure_record_cannot_be_written(self):
        task = self.retry_task()

        def fetch(channel, *args, **kwargs):
            if channel.pk == self.channels[0].pk:
                raise ValueError('upstream unavailable')
            return self.result(channel)

        with patch('web.failures.failed', side_effect=OperationalError('database is locked')):
            self.run_retry(task, fetch)
        self.assertEqual(task.status, 'partial')
        self.assertEqual(task.details[0]['channel_id'], self.channels[0].pk)
        self.assertTrue(Epg.objects.filter(channel_id=str(self.channels[1].pk)).exists())

    def test_retry_skips_channels_disabled_after_task_start(self):
        task = self.retry_task()

        def fetch(channel, *args, **kwargs):
            Channel.objects.filter(pk=self.channels[1].pk).update(ineed=0)
            return self.result(channel)

        self.run_retry(task, fetch)
        self.assertEqual(task.status, 'success')
        self.assertIn('1/1', task.summary)
        self.assertIn('跳过 1', task.summary)

    def test_retry_skips_auto_attempt_limit_without_fetching(self):
        task = self.retry_task()
        task.params['automatic'] = True
        CrawlFailure.objects.update(auto_attempts=3)
        fetch = patch('crawl.crawl.get_epg')
        with fetch as operation:
            self.run_retry(task, operation)
        operation.assert_not_called()
        self.assertEqual(task.status, 'success')
        self.assertIn('0/0', task.summary)
        self.assertIn('跳过 2', task.summary)

    def test_failure_reason_hides_proxy_and_token(self):
        from web.failures import failed
        failed(self.channels[0], self.today,
               'socks5h://account:private-pass@127.0.0.1:1080 token=private-token')
        reason = CrawlFailure.objects.get(channel=self.channels[0]).reason
        self.assertNotIn('private-pass', reason)
        self.assertNotIn('private-token', reason)

    def test_manual_channel_refresh_preserves_previous_day_context(self):
        from crawl.crawl import crawl_channel
        self.config.options['daily_first_full_refresh'] = True
        self.config.save()
        with patch.dict(os.environ, {'EPG_CHANNEL_IDS': str(self.channels[0].pk)}), \
                patch('crawl.crawl.get_epg', return_value={}) as fetch:
            crawl_channel(self.channels[0].pk, self.today, self.today)
        self.assertIsNone(fetch.call_args.kwargs['earliest_date'])

    def test_daily_full_refresh_still_excludes_previous_day_context(self):
        from crawl.crawl import crawl_channel
        self.config.options['daily_first_full_refresh'] = True
        self.config.save()
        with patch.dict(os.environ, {}, clear=True), \
                patch('crawl.crawl.get_epg', return_value={}) as fetch:
            crawl_channel(self.channels[0].pk, self.today, self.today)
        self.assertEqual(fetch.call_args.kwargs['earliest_date'], self.today)

    @override_settings(STORAGES={
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    })
    def test_task_details_show_channel_date_and_escape_errors(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('task-review', password='local-only')
        self.client.force_login(user)
        task = Task.objects.create(kind='retry', status='partial', details=[{
            'channel_id': self.channels[0].pk, 'date': self.today.isoformat(),
            'error': 'database is locked', 'fetch_error': '<script>upstream</script>',
        }])
        response = self.client.get(f'/admin/operations/{task.pk}/')
        self.assertContains(response, f'频道 #{self.channels[0].pk}')
        self.assertContains(response, self.today.isoformat())
        self.assertContains(response, '抓取原因：&lt;script&gt;upstream&lt;/script&gt;')
        self.assertNotContains(response, '<script>upstream</script>')

    def test_nonzero_channel_process_is_never_accepted(self):
        from web.source_concurrency import channel_job
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'result.json'

            def execute(*args):
                output.write_text(json.dumps({'result': {'epgs': [], 'success': 1}}))
                return subprocess.CompletedProcess(args[0], 7)

            with patch('web.source_concurrency._command', side_effect=execute):
                with self.assertRaises(ValueError):
                    channel_job(self.channels[0].pk, self.today, self.today, output, 5)()
            self.assertFalse(output.exists())

    def test_failed_catalog_process_removes_temporary_payload(self):
        from web.source_concurrency import catalog_job
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'result.json'

            def execute(*args):
                output.write_text(json.dumps({'status': 'failed', 'error': 'upstream failure'}))
                return subprocess.CompletedProcess(args[0], 1)

            with patch('web.source_concurrency._command', side_effect=execute):
                with self.assertRaisesRegex(ValueError, 'upstream failure'):
                    catalog_job('cctv', output, 5)()
            self.assertFalse(output.exists())

    def test_invalid_preview_cache_is_refetched(self):
        from web.preview import preview
        result = {'status': 'success', 'count': 0, 'programmes': [], 'message': ''}
        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder), \
                patch('web.preview.run_preview', return_value=result) as fetch:
            preview('cctv', 'cctv1', 'preview-test', force=True)
            cache = next((Path(folder) / 'source-previews').glob('*.json'))
            for invalid in ('[]', 'null', '{"status":"success"}'):
                cache.write_text(invalid)
                self.assertFalse(preview('cctv', 'cctv1', 'preview-test')['cached'])
            self.assertEqual(fetch.call_count, 4)

    def test_cleanup_includes_date_and_retry_results_but_not_active_tasks(self):
        from web.maintenance import candidates
        old = timezone.now() - datetime.timedelta(days=30)
        task = Task.objects.create(kind='epg', status='failed', finished_at=old)
        active = Task.objects.create(kind='epg', status='running')
        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder):
            root = Path(folder) / 'tasks'
            root.mkdir()
            expected = [f'{task.pk}.log', f'{task.pk}-source.json',
                        f'{task.pk}-42-2026-12-06.json', f'{task.pk}-42-2026-12-06-retry.json']
            for name in expected + [f'{active.pk}-42-2026-12-06.json', f'{task.pk}-other.txt']:
                (root / name).write_text('{}')
            self.assertEqual({row['path'] for row in candidates()},
                             {'tasks/' + name for name in expected})
