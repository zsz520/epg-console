import datetime
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from crawl.source_registry import Source, discover
from web.models import AutoScheduleState, Channel, Epg, Task
from web.runtime_config import get_config
from web.scheduling import (
    _rolling_state_key,
    _tick_rolling,
    completed,
    tick,
)
from web.task_runner import (
    _epg_target_dates,
    _supports_target_date,
    main as run_task,
)


def rolling_source(seconds=3600, future_days=None):
    return Source(
        'hnyst',
        '湖南移动易视腾全量',
        Path('hnyst.py'),
        '',
        'get_epgs_hnyst',
        'get_channels_hnyst',
        0,
        True,
        seconds,
        future_days,
    )


class SourceRefreshMetadataTests(SimpleTestCase):
    def write_source(self, directory, value, future=None):
        path = Path(directory) / 'rolling.py'
        future_line = (
            f'SOURCE_FUTURE_DAYS = {future}\n'
            if future is not None else ''
        )
        path.write_text(
            'SOURCE_ID = "rolling"\n'
            'SOURCE_NAME = "滚动来源"\n'
            f'SOURCE_REFRESH_SECONDS = {value}\n'
            f'{future_line}'
            'def get_channels_rolling():\n'
            '    return []\n'
            'def get_epgs_rolling(channel, channel_id, dt, func_arg=0):\n'
            '    return {"epgs": []}\n',
            encoding='utf-8',
        )
        return path

    def test_discover_reads_refresh_seconds(self):
        with tempfile.TemporaryDirectory() as builtin, tempfile.TemporaryDirectory() as external:
            self.write_source(external, '3600')
            sources, errors = discover(Path(builtin), Path(external))
        self.assertEqual(errors, [])
        self.assertEqual(sources['rolling'].refresh_seconds, 3600)
        self.assertIsNone(sources['rolling'].future_days)

    def test_discover_cache_invalidates_when_source_file_changes(self):
        with tempfile.TemporaryDirectory() as builtin, tempfile.TemporaryDirectory() as external:
            self.write_source(external, '3600')
            first, _ = discover(Path(builtin), Path(external))
            self.assertEqual(first['rolling'].refresh_seconds, 3600)
            self.write_source(external, '600')
            second, _ = discover(Path(builtin), Path(external))
            self.assertEqual(second['rolling'].refresh_seconds, 600)

    def test_discover_reads_future_days(self):
        with tempfile.TemporaryDirectory() as builtin, tempfile.TemporaryDirectory() as external:
            self.write_source(external, '3600', '0')
            sources, errors = discover(Path(builtin), Path(external))
        self.assertEqual(errors, [])
        self.assertEqual(sources['rolling'].future_days, 0)

    def test_discover_rejects_invalid_refresh_seconds(self):
        for value in ('59', '86401', 'True', '"3600"'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as builtin, tempfile.TemporaryDirectory() as external:
                self.write_source(external, value)
                sources, errors = discover(Path(builtin), Path(external))
                self.assertNotIn('rolling', sources)
                self.assertTrue(any('SOURCE_REFRESH_SECONDS' in error for error in errors))

    def test_discover_rejects_invalid_future_days(self):
        for value in ('-1', '31', 'True', '"0"'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as builtin, tempfile.TemporaryDirectory() as external:
                self.write_source(external, '3600', value)
                sources, errors = discover(Path(builtin), Path(external))
                self.assertNotIn('rolling', sources)
                self.assertTrue(any('SOURCE_FUTURE_DAYS' in error for error in errors))

    def test_builtin_future_windows_are_registered(self):
        with tempfile.TemporaryDirectory() as external:
            sources, errors = discover(external=Path(external))
        self.assertEqual(errors, [])
        self.assertEqual(sources['cctv'].name, '央视网')
        self.assertEqual(sources['xmltv'].name, 'XMLTV 文件')
        self.assertIsNone(sources['xmltv'].channels)
        self.assertEqual(sources['4gtv'].future_days, 2)
        self.assertEqual(sources['chuanliu'].future_days, 7)
        self.assertEqual(sources['mod'].future_days, 6)
        self.assertEqual(sources['mytvsuper'].future_days, 7)
        self.assertEqual(sources['nowtv'].future_days, 7)
        self.assertEqual(sources['tvmao'].future_days, 6)
        self.assertEqual(sources['tvsou'].future_days, 1)


class RollingScheduleTests(TestCase):
    def setUp(self):
        config = get_config()
        config.auto_crawl = True
        config.save()
        with patch.dict(
            'web.catalog.SOURCE_NAMES',
            {'hnyst': '湖南移动易视腾全量'},
        ):
            self.channel = Channel.objects.create(
                name='湖南卫视4K',
                tvg_name='HNSTV4K',
                tvg_id='HNSTV4K',
                sort='湖南',
                source='hnyst',
                channel_id='<hnyst:HNMG-hunanstv4k>',
                ineed=1,
                has_epg=1,
            )
        self.now = timezone.now()

    @patch('crawl.source_registry.registry', return_value=({'hnyst': rolling_source()}, []))
    def test_due_rolling_source_creates_one_current_day_task(self, _registry):
        _tick_rolling(self.now, get_config())
        task = Task.objects.get(kind='epg', source='hnyst')
        self.assertTrue(task.params['rolling_refresh'])
        self.assertTrue(task.params['environment_crawl'])
        self.assertTrue(task.params['automatic'])
        self.assertEqual(task.params['channel_ids'], [self.channel.pk])
        state = AutoScheduleState.objects.get(pk='rolling:hnyst')
        self.assertEqual(
            state.next_run,
            self.now + datetime.timedelta(seconds=3600),
        )

        _tick_rolling(self.now + datetime.timedelta(seconds=10), get_config())
        self.assertEqual(Task.objects.filter(source='hnyst').count(), 1)
        _tick_rolling(self.now + datetime.timedelta(seconds=3600), get_config())
        self.assertEqual(Task.objects.filter(source='hnyst').count(), 1)
        state.refresh_from_db()
        self.assertEqual(
            state.next_run,
            self.now + datetime.timedelta(seconds=7200),
        )

    @patch('crawl.source_registry.registry', return_value=({'hnyst': rolling_source()}, []))
    def test_main_scheduler_integrates_rolling_source(self, _registry):
        config = get_config()
        config.crawl_on_start = False
        config.save()
        tick(self.now)
        self.assertTrue(
            Task.objects.filter(
                kind='epg',
                source='hnyst',
                params__rolling_refresh=True,
            ).exists()
        )
        self.assertFalse(
            Task.objects.filter(kind='epg', source='').exists()
        )

    @patch('crawl.source_registry.registry', return_value=({'hnyst': rolling_source()}, []))
    def test_completed_rolling_task_waits_full_interval(self, _registry):
        _tick_rolling(self.now, get_config())
        task = Task.objects.get(kind='epg', source='hnyst')
        finished = self.now + datetime.timedelta(minutes=8)
        completed(task, finished)
        state = AutoScheduleState.objects.get(pk='rolling:hnyst')
        self.assertEqual(
            state.next_run,
            finished + datetime.timedelta(seconds=3600),
        )

    @patch('crawl.source_registry.registry', return_value=({'hnyst': rolling_source()}, []))
    def test_whole_source_task_covers_rolling_refresh(self, _registry):
        full = Task.objects.create(kind='epg', source='', params={'automatic': True})
        _tick_rolling(self.now, get_config())
        self.assertFalse(
            Task.objects.filter(source='hnyst', params__rolling_refresh=True).exists()
        )
        state = AutoScheduleState.objects.get(pk='rolling:hnyst')
        self.assertEqual(
            state.next_run,
            self.now + datetime.timedelta(seconds=3600),
        )
        finished = self.now + datetime.timedelta(minutes=5)
        full.status = 'success'
        full.save(update_fields=['status'])
        completed(full, finished)
        state.refresh_from_db()
        self.assertEqual(
            state.next_run,
            finished + datetime.timedelta(seconds=3600),
        )

    @patch('crawl.source_registry.registry', return_value=({'hnyst': rolling_source()}, []))
    def test_auto_crawl_switch_disables_rolling_refresh(self, _registry):
        queued = Task.objects.create(
            kind='epg',
            source='hnyst',
            params={
                'rolling_refresh': True,
                'environment_crawl': True,
                'channel_ids': [self.channel.pk],
            },
        )
        config = get_config()
        config.auto_crawl = False
        config.save()
        _tick_rolling(self.now, config)
        queued.refresh_from_db()
        self.assertEqual(queued.status, 'cancelled')
        self.assertIn('自动抓取已关闭', queued.summary)
        self.assertEqual(Task.objects.filter(source='hnyst').count(), 1)
        self.assertFalse(
            AutoScheduleState.objects.filter(pk='rolling:hnyst').exists()
        )

    def test_rolling_state_key_fits_database_column(self):
        self.assertEqual(_rolling_state_key('hnyst'), 'rolling:hnyst')
        long_key = _rolling_state_key('a' * 20)
        self.assertLessEqual(len(long_key), 20)
        self.assertTrue(long_key.startswith('roll:'))

    def test_rolling_task_only_targets_current_day(self):
        day = datetime.date(2026, 12, 26)
        rolling = SimpleNamespace(params={'rolling_refresh': True})
        normal = SimpleNamespace(params={})
        self.assertEqual(
            _epg_target_dates(day, {'crawl_days': 3}, rolling),
            [day],
        )
        self.assertEqual(
            _epg_target_dates(day, {'crawl_days': 3}, normal),
            [day, day + datetime.timedelta(days=1), day + datetime.timedelta(days=2)],
        )

    def test_future_date_support_uses_any_configured_source(self):
        limits = {'hnyst': 0, 'cctv': None, 'limited': 1}
        self.assertTrue(_supports_target_date(('hnyst',), 0, limits))
        self.assertFalse(_supports_target_date(('hnyst',), 1, limits))
        self.assertTrue(_supports_target_date(('hnyst', 'cctv'), 1, limits))
        self.assertTrue(_supports_target_date(('limited',), 1, limits))
        self.assertFalse(_supports_target_date(('limited',), 2, limits))

    @patch(
        'crawl.source_registry.registry',
        return_value=({'hnyst': rolling_source(future_days=0)}, []),
    )
    def test_full_task_skips_tomorrow_for_no_future_source(self, _registry):
        today = timezone.localdate()
        requested_dates = []
        task = Task.objects.create(kind='epg', source='', params={'automatic': True})

        def make_job(channel_id, run_date, target_date, *args, **kwargs):
            def operation():
                requested_dates.append(target_date)
                start = timezone.make_aware(
                    datetime.datetime.combine(today, datetime.time(12))
                )
                return {
                    'source': 'hnyst',
                    'success': 1,
                    'epgs': [{
                        'channel_id': channel_id,
                        'program_date': target_date,
                        'starttime': start,
                        'endtime': start + datetime.timedelta(hours=1),
                        'title': '当天节目',
                        'desc': '',
                    }],
                }
            return operation

        def run_jobs(jobs, timeout, callback, **kwargs):
            for index, (_, label, operation) in enumerate(jobs):
                callback(index, label, operation(), '', 0)

        with patch('web.source_concurrency.channel_job', side_effect=make_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_jobs), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/tmp/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run_task(task.pk)
        self.assertEqual(requested_dates, [today])

    def test_rolling_task_runner_fetches_only_today(self):
        today = timezone.localdate()
        task = Task.objects.create(
            kind='epg',
            source='hnyst',
            params={
                'automatic': True,
                'rolling_refresh': True,
                'environment_crawl': True,
                'channel_ids': [self.channel.pk],
            },
        )
        requested_dates = []

        def make_job(channel_id, run_date, target_date, *args, **kwargs):
            def operation():
                requested_dates.append(target_date)
                start = timezone.make_aware(
                    datetime.datetime.combine(today, datetime.time(12))
                )
                return {
                    'source': 'hnyst',
                    'success': 1,
                    'epgs': [{
                        'channel_id': channel_id,
                        'program_date': target_date,
                        'starttime': start,
                        'endtime': start + datetime.timedelta(hours=1),
                        'title': '滚动节目',
                        'desc': '',
                    }],
                }
            return operation

        def run_jobs(jobs, timeout, callback, **kwargs):
            for index, (_, label, operation) in enumerate(jobs):
                callback(index, label, operation(), '', 0)

        with patch('web.source_concurrency.channel_job', side_effect=make_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_jobs), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/tmp/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run_task(task.pk)
        task.refresh_from_db()
        self.assertEqual(requested_dates, [today])
        self.assertEqual(task.status, 'success')
        self.assertIn('滚动补全', task.summary)

    def test_epg_task_retention_uses_configured_days_without_name_error(self):
        today = timezone.localdate()
        old_day = today - datetime.timedelta(days=3)
        old_start = timezone.make_aware(
            datetime.datetime.combine(old_day, datetime.time(12))
        )
        Epg.objects.create(
            channel_id=str(self.channel.pk),
            program_date=old_day,
            starttime=old_start,
            endtime=old_start + datetime.timedelta(hours=1),
            title='过期节目',
            descr='',
            source='hnyst',
        )
        config = get_config()
        config.options.update({
            'enable_retention': True,
            'retain_days': 1,
        })
        config.save()
        task = Task.objects.create(
            kind='epg',
            source='hnyst',
            params={
                'automatic': True,
                'rolling_refresh': True,
                'environment_crawl': True,
                'channel_ids': [self.channel.pk],
            },
        )

        def make_job(channel_id, run_date, target_date, *args, **kwargs):
            def operation():
                start = timezone.make_aware(
                    datetime.datetime.combine(today, datetime.time(12))
                )
                return {
                    'source': 'hnyst',
                    'success': 1,
                    'epgs': [{
                        'channel_id': channel_id,
                        'program_date': target_date,
                        'starttime': start,
                        'endtime': start + datetime.timedelta(hours=1),
                        'title': '今天节目',
                        'desc': '',
                    }],
                }
            return operation

        def run_jobs(jobs, timeout, callback, **kwargs):
            for index, (_, label, operation) in enumerate(jobs):
                callback(index, label, operation(), '', 0)

        with patch('crawl.source_registry.registry',
                   return_value=({'hnyst': rolling_source(future_days=0)}, [])), \
                patch('web.source_concurrency.channel_job', side_effect=make_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_jobs), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/tmp/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run_task(task.pk)

        task.refresh_from_db()
        self.assertEqual(task.status, 'success')
        self.assertFalse(
            Epg.objects.filter(
                channel_id=str(self.channel.pk),
                program_date=old_day,
            ).exists()
        )
        self.assertTrue(
            Epg.objects.filter(
                channel_id=str(self.channel.pk),
                program_date=today,
            ).exists()
        )

    def test_rolling_task_does_not_replace_more_complete_existing_day(self):
        today = timezone.localdate()
        for hour in (0, 1):
            start = timezone.make_aware(
                datetime.datetime.combine(today, datetime.time(hour))
            )
            Epg.objects.create(
                channel_id=str(self.channel.pk),
                program_date=today,
                starttime=start,
                endtime=start + datetime.timedelta(hours=1),
                title=f'已有节目{hour}',
                descr='',
                source='hnyst',
            )
        task = Task.objects.create(
            kind='epg',
            source='hnyst',
            params={
                'automatic': True,
                'rolling_refresh': True,
                'environment_crawl': True,
                'channel_ids': [self.channel.pk],
            },
        )

        def make_job(channel_id, run_date, target_date, *args, **kwargs):
            def operation():
                start = timezone.make_aware(
                    datetime.datetime.combine(today, datetime.time(12))
                )
                return {
                    'source': 'hnyst',
                    'success': 1,
                    'epgs': [{
                        'channel_id': channel_id,
                        'program_date': target_date,
                        'starttime': start,
                        'endtime': start + datetime.timedelta(hours=1),
                        'title': '较少的新节目',
                        'desc': '',
                    }],
                }
            return operation

        def run_jobs(jobs, timeout, callback, **kwargs):
            for index, (_, label, operation) in enumerate(jobs):
                callback(index, label, operation(), '', 0)

        with patch('web.source_concurrency.channel_job', side_effect=make_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_jobs), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/tmp/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run_task(task.pk)
        self.assertEqual(
            list(Epg.objects.order_by('starttime').values_list('title', flat=True)),
            ['已有节目0', '已有节目1'],
        )
