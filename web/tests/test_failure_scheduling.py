import datetime
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from web.empty_channels import is_empty_result
from web.models import Channel, CrawlFailure, Task
from web.runtime_config import get_config


class FailureSchedulingTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.tomorrow = self.today + datetime.timedelta(days=1)
        config = get_config()
        config.options = {
            **(config.options or {}),
            'crawl_days': 2,
            'retries': 3,
            'retry_delay_seconds': 0,
            'fallback': True,
            'fetch_previous_day': False,
            'quality_check': False,
            'auto_retry_failures': True,
            'failure_retry_minutes': 5,
            'failure_retry_rounds': 3,
            'failure_retry_batch_size': 50,
        }
        config.save()
        self.channel = Channel.objects.create(
            name='调度测试频道',
            tvg_name='调度测试频道',
            tvg_id='failure-scheduling',
            sort='测试',
            source='cctv',
            channel_id='<cctv:cctv1><tvmao:tvmao1>',
            ineed=1,
            has_epg=1,
        )

    def failure(self, day):
        return CrawlFailure.objects.create(
            channel=self.channel,
            program_date=day,
            next_retry=timezone.now() - datetime.timedelta(minutes=1),
        )

    def empty_result(self, message='该日期暂无有效节目，可能尚未发布'):
        return {'success': 0, 'epgs': [], 'ban': 0, 'msg': message}

    def test_unpublished_and_empty_responses_are_recognized(self):
        for message in (
            '网页没有该日期的节目',
            '没有对应日期的节目单，保留原数据。',
            '该日期暂无有效节目，可能尚未发布。',
            '页面只提供当天节目，不能查询 2026-12-29。',
            '源站返回空页面。',
        ):
            self.assertTrue(is_empty_result(self.empty_result(message)), message)
        for message in ('连接超时', 'HTTP 404', '节目解析失败'):
            self.assertFalse(is_empty_result(self.empty_result(message)), message)

    def test_future_unpublished_result_is_not_retried_but_current_day_is(self):
        from crawl.crawl import get_epg

        with patch('crawl.crawl.epg_func', return_value=self.empty_result()) as fetch:
            result = get_epg(self.channel, self.tomorrow)
        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(result['all_sources_empty'])

        with patch('crawl.crawl.epg_func', return_value=self.empty_result()) as fetch:
            get_epg(self.channel, self.today)
        self.assertEqual(fetch.call_count, 6)

    def test_future_unpublished_result_still_tries_fallback_source(self):
        from crawl.crawl import get_epg

        calls = []

        def fake(channel, identifier, day, func_arg=0, source=0):
            calls.append(source)
            if source == 'cctv':
                return self.empty_result()
            start = timezone.make_aware(
                datetime.datetime.combine(day, datetime.time.min)
            )
            return {
                'success': 1,
                'ban': 0,
                'msg': '',
                'epgs': [{
                    'channel_id': channel.pk,
                    'starttime': start,
                    'endtime': start + datetime.timedelta(hours=1),
                    'title': '明日节目',
                    'desc': '',
                }],
            }

        with patch('crawl.crawl.epg_func', side_effect=fake):
            result = get_epg(self.channel, self.tomorrow)
        self.assertEqual(calls, ['cctv', 'tvmao'])
        self.assertEqual(result['source'], 'tvmao')
        self.assertEqual(len(result['epgs']), 1)

    def test_future_placeholder_schedule_is_not_retried(self):
        from crawl.crawl import get_epg

        placeholder = {
            **self.empty_result('来源返回 2026-12-30 的 6 条节目名称全部相同，疑似异常节目单，已拒绝保存。'),
            'placeholder_schedule': True,
        }
        with patch('crawl.crawl.epg_func', return_value=placeholder) as fetch:
            get_epg(self.channel, self.tomorrow)
        self.assertEqual(fetch.call_count, 2)

    def test_future_failure_is_recorded_without_auto_retry(self):
        from web.failures import failed

        failed(self.channel, self.tomorrow, '未来日期尚未发布')
        row = CrawlFailure.objects.get(channel=self.channel, program_date=self.tomorrow)
        self.assertFalse(row.resolved)
        self.assertIsNone(row.next_retry)
        self.assertEqual(row.auto_attempts, 0)

    def test_scheduled_epg_skips_future_failure_records(self):
        from web.task_runner import main

        task = Task.objects.create(
            kind='epg',
            status='running',
            started_at=timezone.now(),
            params={'channel_ids': [self.channel.pk]},
        )

        def job(*args, **kwargs):
            return lambda: self.empty_result('没有节目')

        def run(jobs, timeout, callback, **kwargs):
            for index, (_, label, operation) in enumerate(jobs):
                callback(index, label, operation(), '', 0)

        with patch('web.source_concurrency.channel_job', side_effect=job), \
                patch('web.source_concurrency.run_jobs', side_effect=run), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            main(task.pk)
        self.assertTrue(
            CrawlFailure.objects.filter(
                channel=self.channel, program_date=self.today
            ).exists()
        )
        self.assertFalse(
            CrawlFailure.objects.filter(
                channel=self.channel, program_date=self.tomorrow
            ).exists()
        )

    def test_automatic_queue_only_includes_current_day_failures(self):
        from web.failures import queue_due

        today_failure = self.failure(self.today)
        self.failure(self.tomorrow)
        now = timezone.now() + datetime.timedelta(minutes=1)
        queue_due(now)
        task = Task.objects.get(kind='retry')
        self.assertEqual(task.params['failure_ids'], [today_failure.pk])

    def test_automatic_queue_ignores_failures_observed_before_their_day(self):
        from web.failures import queue_due

        failure = self.failure(self.today)
        CrawlFailure.objects.filter(pk=failure.pk).update(
            last_failed=timezone.now() - datetime.timedelta(days=1),
        )
        queue_due(timezone.now() + datetime.timedelta(minutes=1))
        self.assertFalse(Task.objects.filter(kind='retry').exists())

    def test_pending_full_epg_blocks_automatic_retry_queue(self):
        from web.failures import queue_due

        self.failure(self.today)
        Task.objects.create(kind='epg', source='', params={'automatic': True})
        queue_due(timezone.now() + datetime.timedelta(minutes=1))
        self.assertFalse(Task.objects.filter(kind='retry').exists())

    def test_pending_rolling_source_blocks_automatic_retry_queue(self):
        from web.failures import queue_due

        self.failure(self.today)
        Task.objects.create(
            kind='epg',
            source='hnyst',
            params={'automatic': True, 'rolling_refresh': True},
        )
        queue_due(timezone.now() + datetime.timedelta(minutes=1))
        self.assertFalse(Task.objects.filter(kind='retry').exists())

    def test_full_epg_task_is_selected_before_older_automatic_retry(self):
        from web.tasks import next_queued_task

        failure = self.failure(self.today)
        retry = Task.objects.create(
            kind='retry',
            params={'automatic': True, 'failure_ids': [failure.pk]},
        )
        full = Task.objects.create(kind='epg', source='', params={'automatic': True})
        self.assertEqual(next_queued_task().pk, full.pk)
        self.assertNotEqual(next_queued_task().pk, retry.pk)

    def test_automatic_retry_skips_future_failures_and_yields_to_full_task(self):
        from web.failures import run

        today_failure = self.failure(self.today)
        tomorrow_failure = self.failure(self.tomorrow)
        other_channel = Channel.objects.create(
            name='调度测试频道2',
            tvg_name='调度测试频道2',
            tvg_id='failure-scheduling-2',
            sort='测试',
            source='cctv',
            channel_id='<cctv:cctv1><tvmao:tvmao1>',
            ineed=1,
            has_epg=1,
        )
        other_failure = CrawlFailure.objects.create(
            channel=other_channel,
            program_date=self.today,
            next_retry=timezone.now() - datetime.timedelta(minutes=1),
        )
        retry = Task.objects.create(
            kind='retry',
            params={
                'automatic': True,
                'failure_ids': [
                    today_failure.pk, other_failure.pk, tomorrow_failure.pk,
                ],
            },
        )
        calls = []

        def fake(channel, day, **kwargs):
            calls.append(day)
            Task.objects.create(kind='epg', source='', params={'automatic': True})
            return self.empty_result('没有节目')

        with patch('crawl.crawl.get_epg', side_effect=fake):
            run(retry)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls, [self.today])
        retry.refresh_from_db()
        self.assertIn('跳过 1', retry.summary)
        self.assertIn('暂停 1', retry.summary)
        self.assertIn('更高优先级抓取任务优先', retry.summary)

    def test_automatic_retry_yields_to_source_specific_epg(self):
        from web.failures import run

        failure = self.failure(self.today)
        retry = Task.objects.create(
            kind='retry',
            params={'automatic': True, 'failure_ids': [failure.pk]},
        )
        Task.objects.create(
            kind='epg',
            source='hnyst',
            params={'automatic': True, 'rolling_refresh': True},
        )
        with patch('crawl.crawl.get_epg') as fetch:
            run(retry)
        fetch.assert_not_called()
        retry.refresh_from_db()
        self.assertIn('暂停 1', retry.summary)
        self.assertIn('更高优先级抓取任务优先', retry.summary)

    def test_automatic_retry_yields_to_manual_retry(self):
        from web.failures import run

        failure = self.failure(self.today)
        retry = Task.objects.create(
            kind='retry',
            params={'automatic': True, 'failure_ids': [failure.pk]},
        )
        Task.objects.create(
            kind='retry',
            params={'failure_ids': [failure.pk]},
        )
        with patch('crawl.crawl.get_epg') as fetch:
            run(retry)
        fetch.assert_not_called()
        retry.refresh_from_db()
        self.assertIn('暂停 1', retry.summary)

    def test_automatic_retry_batch_starts_cooldown_at_completion(self):
        from web.failures import run

        failure = self.failure(self.today)
        retry = Task.objects.create(
            kind='retry',
            params={'automatic': True, 'failure_ids': [failure.pk]},
        )

        def record_failure(*args, **kwargs):
            CrawlFailure.objects.filter(pk=failure.pk).update(
                next_retry=timezone.now() - datetime.timedelta(minutes=1),
                last_failed=timezone.now(),
            )
            return True

        with patch('crawl.crawl.get_epg', return_value=self.empty_result('没有节目')), \
                patch('web.failures.failed', side_effect=record_failure):
            run(retry)
        failure.refresh_from_db()
        self.assertGreater(
            failure.next_retry,
            timezone.now() + datetime.timedelta(minutes=4),
        )
