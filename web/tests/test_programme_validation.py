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
        with self.assertRaisesRegex(ProgrammeDataError, '节目名称全部相同'):
            validate_programme_titles(
                self.records(['邵阳新闻综合频道'] * 3)
            )

    def test_source_result_must_have_varied_titles(self):
        from crawl.spiders import epg_func

        def bad_epg(channel, identifier, day, func_arg=0):
            return {
                'success': 1,
                'epgs': self.records(['邵阳新闻综合频道'] * 4),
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
        health = SourceHealth.objects.get(source_id='cctv', kind='epg')
        self.assertFalse(health.success)
        self.assertEqual(health.category, 'data')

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
