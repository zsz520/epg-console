import datetime
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from web.models import Channel, Epg, SourceHealth
from web.programmes import ProgrammeDataError, validate_programme_titles
from web.runtime_config import get_config


class ProgrammeTitleValidationTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate()
        self.midnight = timezone.make_aware(
            datetime.datetime.combine(self.day, datetime.time.min)
        )
        config = get_config()
        config.options = {
            **(config.options or {}),
            'fallback': True,
            'retries': 1,
            'retry_delay_seconds': 0,
            'fetch_previous_day': False,
            'quality_check': False,
        }
        config.save()
        self.channel = Channel.objects.create(
            name='节目校验频道',
            tvg_name='节目校验频道',
            tvg_id='programme-validation',
            sort='测试',
            source='cctv',
            channel_id='<cctv:cctv1><tvmao:tvmao1>',
            ineed=1,
            has_epg=1,
        )

    def records(self, titles):
        rows = []
        for index, title in enumerate(titles):
            start = self.midnight + datetime.timedelta(hours=index)
            rows.append({
                'channel_id': self.channel.pk,
                'starttime': start,
                'endtime': start + datetime.timedelta(hours=1),
                'title': title,
                'desc': '',
            })
        return rows

    def test_short_or_varied_schedules_are_allowed(self):
        validate_programme_titles(self.records(['同一节目', '同一节目']))
        validate_programme_titles(
            self.records(['早间新闻', '电视剧', '纪录片'])
        )
        validate_programme_titles(
            self.records(['生死连', '生死连', '生死连']),
            channel=self.channel,
        )

    def test_repeated_channel_name_or_placeholder_is_rejected(self):
        channel = Channel(name='邵阳新闻综合', tvg_name='邵阳新闻综合')
        with self.assertRaisesRegex(ProgrammeDataError, '节目名称全部相同'):
            validate_programme_titles(
                self.records(['邵阳新闻综合频道'] * 3),
                channel=channel,
            )
        for rows, channel in (
            (self.records(['精彩节目'] * 24), self.channel),
            (self.records(['电视节目'] * 12), self.channel),
            (
                self.records(['镇江二套'] * 6),
                Channel(name='镇江教育民生'),
            ),
            (
                self.records(['梅州综合'] * 12),
                Channel(name='梅州新闻综合频道'),
            ),
            (self.records(['未知长片'] * 12), self.channel),
        ):
            with self.subTest(sample=rows[0]['title']):
                with self.assertRaisesRegex(ProgrammeDataError, '节目名称全部相同'):
                    validate_programme_titles(rows, channel=channel)

    def test_source_result_must_have_varied_titles(self):
        from crawl.spiders import epg_func

        def bad_epg(channel, identifier, day, func_arg=0):
            return {
                'success': 1,
                'epgs': self.records(['节目校验频道'] * 4),
                'msg': '',
                'ban': 0,
            }

        with patch.dict('crawl.spiders.epg_funcs', {'cctv': bad_epg}, clear=False):
            result = epg_func(
                self.channel, 'cctv1', self.day, source='cctv',
            )
        self.assertEqual(result['success'], 0)
        self.assertEqual(result['epgs'], [])
        self.assertIn('节目名称全部相同', result['msg'])
        self.assertTrue(result['placeholder_schedule'])
        health = SourceHealth.objects.get(source_id='cctv', kind='epg')
        self.assertFalse(health.success)
        self.assertEqual(health.category, 'data')

    def test_future_placeholder_schedule_does_not_pollute_source_health(self):
        from crawl.spiders import epg_func

        tomorrow = self.day + datetime.timedelta(days=1)
        rows = []
        for index in range(4):
            start = self.midnight + datetime.timedelta(days=1, hours=index)
            rows.append({
                'channel_id': self.channel.pk,
                'starttime': start,
                'endtime': start + datetime.timedelta(hours=1),
                'title': '节目校验频道',
                'desc': '',
            })
        health = SourceHealth.objects.create(
            source_id='cctv', kind='epg', success=True,
            consecutive_failures=0, failure_count=0,
        )

        def future_bad_epg(channel, identifier, day, func_arg=0):
            return {'success': 1, 'epgs': rows, 'msg': '', 'ban': 0}

        with patch.dict('crawl.spiders.epg_funcs', {'cctv': future_bad_epg}, clear=False):
            result = epg_func(
                self.channel, 'cctv1', tomorrow, source='cctv',
            )
        self.assertTrue(result['placeholder_schedule'])
        health.refresh_from_db()
        self.assertTrue(health.success)
        self.assertEqual(health.consecutive_failures, 0)
        self.assertEqual(health.failure_count, 0)

    def test_future_availability_message_does_not_pollute_source_health(self):
        from crawl.spiders import epg_func

        tomorrow = self.day + datetime.timedelta(days=1)
        health = SourceHealth.objects.create(
            source_id='cctv', kind='epg', success=True,
            consecutive_failures=0, failure_count=0,
        )

        def future_unpublished(channel, identifier, day, func_arg=0):
            return {
                'success': 0,
                'epgs': [],
                'msg': '看巴南APP：官方接口只提供今日节目，不支持历史或未来日期。',
                'ban': 0,
                'error_category': 'unknown',
            }

        with patch.dict(
            'crawl.spiders.epg_funcs',
            {'cctv': future_unpublished},
            clear=False,
        ):
            result = epg_func(
                self.channel, 'cctv1', tomorrow, source='cctv',
            )
        self.assertEqual(result['success'], 0)
        health.refresh_from_db()
        self.assertTrue(health.success)
        self.assertEqual(health.consecutive_failures, 0)
        self.assertEqual(health.failure_count, 0)

    def test_source_result_accepts_repeated_drama_title(self):
        from crawl.spiders import epg_func

        def good_epg(channel, identifier, day, func_arg=0):
            return {
                'success': 1,
                'epgs': self.records(['生死连'] * 3),
                'msg': '',
                'ban': 0,
            }

        with patch.dict('crawl.spiders.epg_funcs', {'cctv': good_epg}, clear=False):
            result = epg_func(
                self.channel, 'cctv1', self.day, source='cctv',
            )
        self.assertEqual(result['success'], 1)
        self.assertEqual(
            [row['title'] for row in result['epgs']],
            ['生死连', '生死连', '生死连'],
        )

    def test_invalid_primary_falls_back_to_next_source(self):
        from crawl.crawl import get_epg

        def bad_epg(channel, identifier, day, func_arg=0):
            return {
                'success': 1,
                'epgs': self.records(['节目校验频道'] * 4),
                'msg': '',
                'ban': 0,
            }

        def good_epg(channel, identifier, day, func_arg=0):
            return {
                'success': 1,
                'epgs': self.records(['早间新闻', '电视剧', '纪录片', '晚间新闻']),
                'msg': '',
                'ban': 0,
            }

        with patch.dict(
            'crawl.spiders.epg_funcs',
            {'cctv': bad_epg, 'tvmao': good_epg},
            clear=False,
        ):
            result = get_epg(self.channel, self.day)
        self.assertEqual(result['success'], 1)
        self.assertEqual(result['source'], 'tvmao')
        self.assertEqual(
            [row['title'] for row in result['epgs']],
            ['早间新闻', '电视剧', '纪录片', '晚间新闻'],
        )
        self.assertFalse(
            Epg.objects.filter(channel_id=str(self.channel.pk)).exists()
        )

    def test_ingest_accepts_repeated_drama_title(self):
        from web.ingest import save_programmes

        saved = save_programmes(
            self.channel,
            {'epgs': self.records(['生死连'] * 3), 'source': 'cctv'},
        )
        self.assertEqual(saved, 3)
        self.assertEqual(
            list(Epg.objects.filter(channel_id=str(self.channel.pk)).values_list(
                'title', flat=True,
            )),
            ['生死连', '生死连', '生死连'],
        )

    def test_ingest_refuses_invalid_result_without_replacing_saved_data(self):
        from web.ingest import save_programmes
        old_start = self.midnight
        Epg.objects.create(
            channel_id=str(self.channel.pk),
            program_date=self.day,
            starttime=old_start,
            endtime=old_start + datetime.timedelta(hours=1),
            title='原有节目',
            descr='',
            source='old-source',
        )
        with self.assertRaisesRegex(ProgrammeDataError, '节目名称全部相同'):
            save_programmes(
                self.channel,
                {'epgs': self.records(['节目校验频道'] * 4), 'source': 'cctv'},
            )
        self.assertEqual(
            list(Epg.objects.filter(channel_id=str(self.channel.pk)).values_list(
                'title', flat=True,
            )),
            ['原有节目'],
        )
