import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from web.epg_override import parse_override_params, resolve_channels, run
from web.models import Channel, CrawlFailure, Epg, Task
from web.runtime_config import get_config

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def channel(name, identity, sort='央视', enabled=1, source='cctv'):
    return Channel.objects.create(
        name=name, tvg_name=identity, tvg_id=identity, sort=sort,
        source=source, channel_id=f'<{source}:{identity}>',
        ineed=enabled, has_epg=enabled,
    )


def programme(ch, day, title, hour=0):
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))
    return {
        'channel_id': ch.pk, 'starttime': start,
        'endtime': start + datetime.timedelta(hours=1),
        'program_date': day, 'title': title, 'desc': '', 'source': ch.source,
    }


def run_sync(jobs, timeout, callback, **kwargs):
    for index, (_, label, operation) in enumerate(jobs):
        try:
            result, error = operation(), ''
        except Exception as exc:
            result, error = None, exc
        callback(index, label, result, error, 0)


@override_settings(STORAGES=STATIC)
class EpgOverrideTests(TestCase):
    def setUp(self):
        get_config()
        self.first = channel('央视一台', 'cctv1', '央视')
        self.second = channel('卫视频道', 'sat1', '卫视')
        self.tvmao = channel('电视猫频道', 'tvmao1', '卫视', source='tvmao')
        self.disabled = channel('停用频道', 'off1', '央视', enabled=0)
        self.day = datetime.date(2026, 12, 24)

    def test_parse_params_and_resolve_scopes(self):
        self.assertEqual(parse_override_params({
            'date': '2026-12-24', 'scope': 'all',
        }), {'date': '2026-12-24', 'scope': 'all', 'force': True})
        self.assertEqual(
            [row.pk for row in resolve_channels({'scope': 'categories', 'categories': ['央视']})],
            [self.first.pk],
        )
        self.assertEqual(
            [row.pk for row in resolve_channels({'scope': 'channels', 'channel_ids': [self.second.pk]})],
            [self.second.pk],
        )
        self.assertEqual(
            [row.pk for row in resolve_channels({'scope': 'sources', 'sources': ['tvmao']})],
            [self.tvmao.pk],
        )
        self.assertEqual(
            parse_override_params({
                'date': '2026-12-24', 'scope': 'sources', 'override_sources': ['tvmao'],
            })['sources'],
            ['tvmao'],
        )
        self.assertNotIn(self.disabled.pk, [row.pk for row in resolve_channels({'scope': 'all'})])
        with self.assertRaises(ValidationError):
            parse_override_params({'date': 'bad', 'scope': 'all'})
        with self.assertRaises(ValidationError):
            parse_override_params({'date': '1999-12-31', 'scope': 'all'})
        with self.assertRaises(ValidationError):
            parse_override_params({'date': '2026-12-24', 'scope': 'categories', 'categories': ['不存在']})
        with self.assertRaises(ValidationError):
            parse_override_params({'date': '2026-12-24', 'scope': 'channels', 'channel_ids': [self.disabled.pk]})
        with self.assertRaises(ValidationError):
            parse_override_params({'date': '2026-12-24', 'scope': 'channels'})
        with self.assertRaises(ValidationError):
            parse_override_params({'date': '2026-12-24', 'scope': 'sources', 'sources': []})
        with self.assertRaises(ValidationError):
            parse_override_params({'date': '2026-12-24', 'scope': 'sources', 'sources': ['missing']})

    def test_parse_date_range_and_problem_scope(self):
        parsed = parse_override_params({
            'date': '2026-12-24', 'end_date': '2026-12-26',
            'scope': 'channels', 'channel_ids': [self.first.pk],
        })
        self.assertEqual(parsed['date'], '2026-12-24')
        self.assertEqual(parsed['end_date'], '2026-12-26')
        with self.assertRaises(ValidationError):
            parse_override_params({
                'date': '2026-12-24', 'end_date': '2026-12-23', 'scope': 'all',
            })
        with self.assertRaises(ValidationError):
            parse_override_params({
                'date': '2026-01-01', 'end_date': '2026-02-02', 'scope': 'all',
            })
        Epg.objects.create(
            channel_id=str(self.first.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='单条节目', descr='', source='cctv',
        )
        for hour in (0, 1):
            Epg.objects.create(
                channel_id=str(self.tvmao.pk), program_date=self.day,
                starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(hour))),
                endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(hour + 1))),
                title=f'正常节目{hour}', descr='', source='tvmao',
            )
        CrawlFailure.objects.create(channel=self.tvmao, program_date=self.day, resolved=False)
        self.assertEqual(
            {row.pk for row in resolve_channels({
                'scope': 'problems', 'date': self.day.isoformat(),
                'problems': ['missing', 'sparse'],
            })},
            {self.first.pk, self.second.pk},
        )
        self.assertEqual(
            [row.pk for row in resolve_channels({
                'scope': 'problems', 'date': self.day.isoformat(), 'problems': ['failed'],
            })],
            [self.tvmao.pk],
        )
        self.assertEqual(
            parse_override_params({
                'date': self.day.isoformat(), 'scope': 'problems',
                'problems': ['missing', 'sparse'],
            })['problems'],
            ['missing', 'sparse'],
        )
        with self.assertRaises(ValidationError):
            parse_override_params({
                'date': self.day.isoformat(), 'scope': 'problems', 'problems': [],
            })

    def test_success_overwrites_selected_date_regenerates_xml_and_queues_push(self):
        Epg.objects.create(
            channel_id=str(self.first.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='旧节目', descr='', source='cctv',
        )
        failure = CrawlFailure.objects.create(channel=self.first, program_date=self.day)
        task = Task.objects.create(
            kind='epg_override', status='running',
            params={'date': self.day.isoformat(), 'scope': 'channels',
                    'channel_ids': [self.first.pk], 'force': True},
        )
        other = self.day + datetime.timedelta(days=1)
        result = {
            'success': 1, 'source': 'cctv',
            'epgs': [programme(self.first, self.day, '新节目'),
                     programme(self.first, other, '不应写入')],
            'last_program_date': self.day,
        }

        def channel_job(*args, **kwargs):
            return lambda: result

        pushed = Task(pk=999)
        with patch('web.source_concurrency.channel_job', side_effect=channel_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_sync), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')) as gen_xml, \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export', return_value=pushed):
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'success')
        self.assertIn('成功 1/1', task.summary)
        self.assertIn('Git 推送任务 #999 已排队', task.summary)
        self.assertEqual(gen_xml.call_count, 4)
        self.assertEqual(list(Epg.objects.filter(channel_id=str(self.first.pk)).values_list('title', flat=True)),
                         ['新节目'])
        failure.refresh_from_db()
        self.assertTrue(failure.resolved)

    def test_failure_preserves_old_programmes_and_skips_export(self):
        old = Epg.objects.create(
            channel_id=str(self.first.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='旧节目', descr='', source='cctv',
        )
        task = Task.objects.create(
            kind='epg_override', status='running',
            params={'date': self.day.isoformat(), 'scope': 'channels',
                    'channel_ids': [self.first.pk], 'force': True},
        )
        with patch('web.source_concurrency.channel_job',
                   return_value=lambda: {'success': 0, 'epgs': [], 'msg': '上游暂无节目'}), \
                patch('web.source_concurrency.run_jobs', side_effect=run_sync), \
                patch('crawl.crawl.gen_xml') as gen_xml, \
                patch('web.git_push.queue_after_export') as push:
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        self.assertIn('保留旧数据', task.summary)
        self.assertTrue(Epg.objects.filter(pk=old.pk, title='旧节目').exists())
        gen_xml.assert_not_called()
        push.assert_not_called()

    def test_partial_success_overwrites_only_successful_channel(self):
        old_second = Epg.objects.create(
            channel_id=str(self.second.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='旧的卫视节目', descr='', source='cctv',
        )
        task = Task.objects.create(
            kind='epg_override', status='running',
            params={'date': self.day.isoformat(), 'scope': 'channels',
                    'channel_ids': [self.first.pk, self.second.pk], 'force': True},
        )
        results = {
            self.first.pk: {'success': 1, 'source': 'cctv',
                            'epgs': [programme(self.first, self.day, '新央视节目')],
                            'last_program_date': self.day},
            self.second.pk: {'success': 0, 'epgs': [], 'msg': '来源失败'},
        }
        def channel_job(channel_id, *args, **kwargs):
            return lambda: results[channel_id]
        with patch('web.source_concurrency.channel_job', side_effect=channel_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_sync), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'partial')
        self.assertIn('成功 1/2', task.summary)
        self.assertIn('失败 1 个', task.summary)
        self.assertEqual(Epg.objects.get(channel_id=str(self.first.pk)).title, '新央视节目')
        self.assertTrue(Epg.objects.filter(pk=old_second.pk, title='旧的卫视节目').exists())

    def test_source_scope_overwrites_only_selected_source(self):
        old_first = Epg.objects.create(
            channel_id=str(self.first.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='旧央视节目', descr='', source='cctv',
        )
        Epg.objects.create(
            channel_id=str(self.tvmao.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='旧电视猫节目', descr='', source='tvmao',
        )
        task = Task.objects.create(
            kind='epg_override', status='running',
            params={'date': self.day.isoformat(), 'scope': 'sources',
                    'sources': ['tvmao'], 'force': True},
        )
        result = {
            'success': 1, 'source': 'tvmao',
            'epgs': [programme(self.tvmao, self.day, '新电视猫节目')],
            'last_program_date': self.day,
        }
        def channel_job(*args, **kwargs):
            return lambda: result
        with patch('web.source_concurrency.channel_job', side_effect=channel_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_sync), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'success')
        self.assertIn('来源 tvmao', task.source_label)
        self.assertTrue(Epg.objects.filter(pk=old_first.pk, title='旧央视节目').exists())
        self.assertEqual(Epg.objects.get(channel_id=str(self.tvmao.pk)).title, '新电视猫节目')

    def test_date_range_replaces_only_successful_dates_and_keeps_failed_date(self):
        next_day = self.day + datetime.timedelta(days=1)
        old_day = Epg.objects.create(
            channel_id=str(self.first.pk), program_date=self.day,
            starttime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(1))),
            title='旧第一天', descr='', source='cctv',
        )
        old_next = Epg.objects.create(
            channel_id=str(self.first.pk), program_date=next_day,
            starttime=timezone.make_aware(datetime.datetime.combine(next_day, datetime.time())),
            endtime=timezone.make_aware(datetime.datetime.combine(next_day, datetime.time(1))),
            title='旧第二天', descr='', source='cctv',
        )
        task = Task.objects.create(
            kind='epg_override', status='running',
            params={'date': self.day.isoformat(), 'end_date': next_day.isoformat(),
                    'scope': 'channels', 'channel_ids': [self.first.pk], 'force': True},
        )
        results = {
            self.day: {
                'success': 1, 'source': 'cctv',
                'epgs': [programme(self.first, self.day, '新第一天', 0),
                         programme(self.first, self.day, '新第一天二', 1)],
                'last_program_date': self.day,
            },
            next_day: {'success': 0, 'epgs': [], 'msg': '第二天抓取失败'},
        }
        def channel_job(channel_id, run_date, target_date, *args, **kwargs):
            return lambda: results[target_date]
        with patch('web.source_concurrency.channel_job', side_effect=channel_job), \
                patch('web.source_concurrency.run_jobs', side_effect=run_sync), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export'):
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'partial')
        self.assertIn('成功 1/2 个频道日期', task.summary)
        self.assertIn('2026-12-24 ~ 2026-12-25', task.summary)
        self.assertFalse(Epg.objects.filter(pk=old_day.pk).exists())
        self.assertEqual(Epg.objects.filter(channel_id=str(self.first.pk), program_date=self.day).count(), 2)
        self.assertTrue(Epg.objects.filter(pk=old_next.pk, title='旧第二天').exists())

    def test_operations_start_validates_and_enqueues_override(self):
        user = get_user_model().objects.create_superuser('override-admin', password='test')
        self.client.force_login(user)
        response = self.client.post('/admin/operations/start/', {
            'kind': 'epg_override', 'date': '2026-12-24',
            'scope': 'channels', 'channel_ids': [str(self.first.pk)],
        })
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(kind='epg_override')
        self.assertEqual(task.params['channel_ids'], [self.first.pk])
        self.assertTrue(task.params['force'])
        self.assertIn('2026-12-24', task.source_label)
        self.client.post('/admin/operations/start/', {
            'kind': 'epg_override', 'date': '2026-12-24',
            'scope': 'sources', 'override_sources': ['tvmao'],
        })
        source_task = Task.objects.filter(kind='epg_override').order_by('-pk').first()
        self.assertEqual(source_task.params['scope'], 'sources')
        self.assertEqual(source_task.params['sources'], ['tvmao'])
        self.assertContains(self.client.get('/admin/operations/'), '指定日期覆盖重抓')
        self.assertContains(self.client.get('/admin/operations/'), '指定来源')
        self.assertEqual(self.client.post('/admin/operations/start/', {
            'kind': 'epg_override', 'date': 'bad', 'scope': 'all',
        }).status_code, 400)
        self.assertEqual(self.client.post('/admin/operations/start/', {
            'kind': 'epg_override', 'date': '2026-12-24', 'scope': 'channels',
            'channel_ids': [str(self.disabled.pk)],
        }).status_code, 400)

    def test_task_runner_dispatches_override(self):
        from web.task_runner import main
        task = Task.objects.create(
            kind='epg_override',
            params={'date': self.day.isoformat(), 'scope': 'all', 'force': True},
        )
        with patch('web.epg_override.run') as runner:
            main(task.pk)
        runner.assert_called_once_with(task)

    def test_override_fetch_disables_previous_day_context(self):
        from crawl.crawl import crawl_channel
        with patch.dict('os.environ', {'EPG_NO_PREVIOUS_CONTEXT': '1'}), \
                patch('crawl.crawl.get_epg', return_value={'epgs': []}) as fetch:
            crawl_channel(self.first.pk, datetime.date(2026, 12, 25), self.day)
        self.assertEqual(fetch.call_args.kwargs['earliest_date'], self.day)

    def test_task_detail_renders_override_results(self):
        user = get_user_model().objects.create_superuser('override-detail', password='test')
        task = Task.objects.create(
            kind='epg_override', status='partial',
            params={'date': self.day.isoformat(), 'scope': 'channels',
                    'channel_ids': [self.first.pk, self.second.pk], 'force': True},
            details=[
                {'override': True, 'channel_id': self.first.pk, 'name': self.first.name,
                 'date': self.day.isoformat(), 'status': 'success', 'saved': 12},
                {'override': True, 'channel_id': self.second.pk, 'name': self.second.name,
                 'date': self.day.isoformat(), 'status': 'failed', 'error': '上游失败'},
            ],
        )
        self.client.force_login(user)
        response = self.client.get(f'/admin/operations/{task.pk}/')
        self.assertContains(response, '已覆盖 12 条节目')
        self.assertContains(response, '失败，保留旧数据')
        self.assertContains(response, '上游失败')
