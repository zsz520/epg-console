import datetime
import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from web.models import Channel, CrawlFailure, Epg, Task
from web.runtime_config import get_config


class SourceRoundSchedulerTests(SimpleTestCase):
    def test_same_source_finishes_round_before_retrying_failed_jobs(self):
        from web.source_concurrency import run_jobs

        calls = []
        results = []

        def operation(label, fail_times):
            def run():
                attempt = sum(1 for name, _ in calls if name == label) + 1
                calls.append((label, attempt))
                if attempt <= fail_times:
                    return {'epgs': [], 'msg': '上游失败'}
                return {'epgs': [{'title': 'ok'}]}
            return run

        jobs = [
            ('same', 'A', operation('A', 1)),
            ('same', 'B', operation('B', 0)),
            ('same', 'C', operation('C', 1)),
        ]
        with patch('web.source_concurrency.source_workers', return_value=1):
            run_jobs(
                jobs, 5,
                lambda index, label, result, error, elapsed: results.append(
                    (label, bool((result or {}).get('epgs')))
                ),
                source_limit=1,
                retry_rounds=2,
                retry_delay_seconds=0,
                should_retry=lambda index, label, result, error: bool(
                    error or not (result or {}).get('epgs')
                ),
            )
        self.assertEqual(
            calls,
            [('A', 1), ('B', 1), ('C', 1), ('A', 2), ('C', 2)],
        )
        self.assertEqual(
            sorted(results),
            [('A', True), ('B', True), ('C', True)],
        )

    def test_future_unpublished_results_do_not_enter_retry_rounds(self):
        from web.source_concurrency import retryable_epg_result

        today = timezone.localdate()
        tomorrow = today + datetime.timedelta(days=1)
        unpublished = {
            'epgs': [], 'msg': '该日期暂无有效节目，可能尚未发布',
            'all_sources_empty': True,
        }
        self.assertFalse(retryable_epg_result(
            unpublished, target_date=tomorrow, run_date=today,
        ))
        self.assertTrue(retryable_epg_result(
            {'epgs': [], 'msg': '连接超时'},
            target_date=tomorrow, run_date=today,
        ))
        self.assertTrue(retryable_epg_result(
            unpublished, target_date=today, run_date=today,
        ))


class SourceRoundCrawlTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        config = get_config()
        config.options = {
            **(config.options or {}),
            'crawl_days': 1,
            'retries': 2,
            'retry_delay_seconds': 0,
            'fallback': True,
            'fetch_previous_day': False,
            'quality_check': False,
            'enable_recrawl': False,
            'enable_retention': False,
            'daily_first_full_refresh': False,
            'auto_retry_failures': True,
            'failure_retry_minutes': 5,
            'failure_retry_rounds': 3,
            'failure_retry_batch_size': 50,
        }
        config.save()
        self.first = self.channel('轮次频道一', 'round-1')
        self.second = self.channel('轮次频道二', 'round-2')

    def channel(self, name, identity):
        return Channel.objects.create(
            name=name, tvg_name=identity, tvg_id=identity, sort='测试',
            source='cctv', channel_id=f'<cctv:{identity}>',
            ineed=1, has_epg=1,
        )

    def programme(self, channel, day, title='轮次节目'):
        start = timezone.make_aware(
            datetime.datetime.combine(day, datetime.time(12))
        )
        return {
            'channel_id': channel.pk,
            'program_date': day,
            'starttime': start,
            'endtime': start + datetime.timedelta(hours=1),
            'title': title,
            'desc': '',
            'source': 'cctv',
        }

    def test_round_mode_get_epg_uses_one_attempt_per_source(self):
        from crawl.crawl import get_epg

        channel = Channel.objects.create(
            name='双来源频道', tvg_name='dual-source', tvg_id='dual-source',
            sort='测试', source='cctv',
            channel_id='<cctv:cctv1><tvmao:tvmao1>',
            ineed=1, has_epg=1,
        )
        result = {'success': 0, 'epgs': [], 'ban': 0, 'msg': '暂无节目'}
        with patch('crawl.crawl.epg_func', return_value=result) as fetch:
            get_epg(channel, self.today, round_retry=True)
        self.assertEqual(fetch.call_count, 2)

    def test_channel_job_round_mode_defers_ban_retry(self):
        from web.source_concurrency import channel_job

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'result.json'

            def execute(*args):
                output.write_text(json.dumps({
                    'result': {
                        'success': 0, 'epgs': [], 'ban': 1,
                        'msg': '来源限流', 'source': 'cctv',
                    },
                }))
                return subprocess.CompletedProcess(args[0], 0)

            with patch('web.source_concurrency._command', side_effect=execute) as command:
                result = channel_job(
                    self.first.pk, self.today, self.today, output, 5,
                    round_retry=True,
                )()
        self.assertEqual(command.call_count, 1)
        self.assertEqual(result['ban'], 1)

    def test_bulk_epg_retries_two_channels_together_after_full_round(self):
        from web.task_runner import main

        task = Task.objects.create(
            kind='epg', status='running', started_at=timezone.now(),
            params={'channel_ids': [self.first.pk, self.second.pk]},
        )
        attempts = {}
        order = []
        job_flags = []

        def make_job(channel_id, run_date, target_date, *args, **kwargs):
            env = args[2] if len(args) > 2 else {}
            job_flags.append((
                kwargs.get('round_retry'),
                env.get('EPG_ROUND_RETRY'),
            ))
            channel = self.first if channel_id == self.first.pk else self.second

            def operation():
                attempt = attempts.get(channel_id, 0) + 1
                attempts[channel_id] = attempt
                order.append((channel_id, attempt))
                if attempt == 1:
                    return {
                        'success': 0, 'epgs': [], 'ban': 0,
                        'msg': '本轮失败', 'source': 'cctv',
                    }
                return {
                    'success': 1, 'ban': 0, 'msg': '', 'source': 'cctv',
                    'epgs': [self.programme(channel, target_date)],
                }
            return operation

        with patch('web.source_concurrency.channel_job', side_effect=make_job), \
                patch('web.source_concurrency.source_workers', return_value=1), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            main(task.pk)
        task.refresh_from_db()
        self.assertEqual(task.status, 'success')
        self.assertEqual([attempt for _, attempt in order], [1, 1, 2, 2])
        self.assertEqual({order[0][0], order[1][0]}, {self.first.pk, self.second.pk})
        self.assertEqual(order[0][0], order[2][0])
        self.assertEqual(order[1][0], order[3][0])
        self.assertEqual(job_flags, [(True, '1'), (True, '1')])
        self.assertEqual(Epg.objects.count(), 2)
        self.assertFalse(CrawlFailure.objects.filter(resolved=False).exists())

    def test_failure_retry_task_runs_source_rounds_and_records_final_failure_once(self):
        from web.failures import run

        now = timezone.now()
        first_failure = CrawlFailure.objects.create(
            channel=self.first, program_date=self.today,
            next_retry=now - datetime.timedelta(minutes=1),
            last_failed=now,
        )
        second_failure = CrawlFailure.objects.create(
            channel=self.second, program_date=self.today,
            next_retry=now - datetime.timedelta(minutes=1),
            last_failed=now,
        )
        task = Task.objects.create(
            kind='retry', status='running', started_at=now,
            params={
                'automatic': True,
                'failure_ids': [first_failure.pk, second_failure.pk],
            },
        )
        calls = []
        counts = {}

        def fetch(channel, day, **kwargs):
            self.assertTrue(kwargs.get('round_retry'))
            attempt = counts.get(channel.pk, 0) + 1
            counts[channel.pk] = attempt
            calls.append((channel.pk, attempt))
            if channel.pk == self.second.pk or attempt == 1:
                return {
                    'success': 0, 'epgs': [], 'ban': 0,
                    'msg': '上游失败', 'source': 'cctv',
                }
            return {
                'success': 1, 'ban': 0, 'msg': '', 'source': 'cctv',
                'epgs': [self.programme(channel, day)],
            }

        with patch('crawl.crawl.get_epg', side_effect=fetch), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('web.git_push.queue_after_export'):
            run(task)
        task.refresh_from_db()
        first_failure.refresh_from_db()
        second_failure.refresh_from_db()
        self.assertEqual(task.status, 'partial')
        self.assertIn('1/2 成功', task.summary)
        self.assertEqual([attempt for _, attempt in calls], [1, 1, 2, 2])
        self.assertEqual({calls[0][0], calls[1][0]}, {self.first.pk, self.second.pk})
        self.assertEqual(calls[0][0], calls[2][0])
        self.assertEqual(calls[1][0], calls[3][0])
        self.assertTrue(first_failure.resolved)
        self.assertFalse(second_failure.resolved)
        self.assertEqual(second_failure.auto_attempts, 1)
        self.assertEqual(second_failure.attempts, 1)
        self.assertGreater(
            second_failure.next_retry,
            now + datetime.timedelta(minutes=4),
        )

    def test_override_retries_failed_channels_together_after_source_round(self):
        from web.epg_override import run

        task = Task.objects.create(
            kind='epg_override', status='running', started_at=timezone.now(),
            params={
                'date': self.today.isoformat(),
                'scope': 'channels',
                'channel_ids': [self.first.pk, self.second.pk],
                'force': True,
            },
        )
        attempts = {}
        order = []
        flags = []

        def make_job(channel_id, run_date, target_date, *args, **kwargs):
            env = args[2] if len(args) > 2 else {}
            flags.append((
                kwargs.get('round_retry'),
                env.get('EPG_ROUND_RETRY'),
            ))
            channel = self.first if channel_id == self.first.pk else self.second

            def operation():
                attempt = attempts.get(channel_id, 0) + 1
                attempts[channel_id] = attempt
                order.append((channel_id, attempt))
                if attempt == 1:
                    return {
                        'success': 0, 'epgs': [], 'ban': 0,
                        'msg': '本轮失败', 'source': 'cctv',
                    }
                return {
                    'success': 1, 'ban': 0, 'msg': '', 'source': 'cctv',
                    'epgs': [self.programme(channel, target_date)],
                }
            return operation

        with patch('web.source_concurrency.channel_job', side_effect=make_job), \
                patch('web.source_concurrency.source_workers', return_value=1), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'success')
        self.assertEqual([attempt for _, attempt in order], [1, 1, 2, 2])
        self.assertEqual({order[0][0], order[1][0]}, {self.first.pk, self.second.pk})
        self.assertEqual(order[0][0], order[2][0])
        self.assertEqual(order[1][0], order[3][0])
        self.assertEqual(flags, [(True, '1'), (True, '1')])
        self.assertEqual(Epg.objects.count(), 2)
