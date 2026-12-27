import datetime
import os
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path

from django.test import TestCase, override_settings
from django.utils import timezone

from web.catalog import name_key
from web.models import Channel, Channel_list, Epg, LogoMapping, XmltvFeed
from web.runtime_config import get_config
from web.xmltv import (
    build_history,
    build_index,
    fallback_programmes,
    history_path,
    identifier,
)


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class DiypSeparateMatchingTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='diyp-separate-'))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.data, True)
        config = get_config()
        config.options = {
            **(config.options or {}),
            'diyp_rate_limit_enabled': False,
        }
        config.save()
        self.day = timezone.localdate()

    def make_channel(self, name, *, logo='', enabled=True):
        return Channel.objects.create(
            name=name,
            tvg_name=name,
            tvg_id=name,
            sort='北京',
            source='cctv',
            channel_id=f'<cctv:{name}>',
            logo=logo,
            ineed=1 if enabled else 0,
            has_epg=1 if enabled else 0,
        )

    def set_logo(self, channel, logo):
        channel.logo = logo
        channel.save(update_fields=['logo'])
        return channel

    def add_programme(self, channel, title='北京新闻', day=None):
        day = day or self.day
        start = timezone.make_aware(
            datetime.datetime.combine(day, datetime.time(8))
        )
        Epg.objects.create(
            channel_id=str(channel.pk),
            program_date=day,
            starttime=start,
            endtime=start + datetime.timedelta(hours=1),
            title=title,
            descr='',
            source='cctv',
        )

    def add_xmltv(self, name, channel_rows, programmes, aliases=None, priority=100):
        aliases = aliases or {}
        feed = XmltvFeed.objects.create(
            name=name,
            url=f'https://example.test/{uuid.uuid4().hex}.xml',
            enabled=True,
            priority=priority,
        )
        feed.snapshot = f'{feed.pk}-{uuid.uuid4().hex}'
        feed.save(update_fields=['snapshot'])
        root = self.data / 'xmltv' / feed.snapshot
        root.mkdir(parents=True)
        xml = root / 'source.xml'
        channel_xml = ''.join(
            f'<channel id="{channel_id}">'
            f'<display-name>{display_name}</display-name>'
            + ''.join(
                f'<display-name>{alias}</display-name>'
                for alias in aliases.get(channel_id, ())
            )
            +
            f'<icon src="{logo}"/></channel>'
            for channel_id, display_name, logo in channel_rows
        )
        programme_xml = ''.join(
            f'<programme channel="{channel_id}" start="{start}" stop="{stop}">'
            f'<title>{title}</title><desc></desc></programme>'
            for channel_id, start, stop, title in programmes
        )
        xml.write_text(f'<tv>{channel_xml}{programme_xml}</tv>', encoding='utf-8')
        build_index(xml, root / 'index.sqlite3', feed.pk)
        return feed

    def test_epg_and_logo_resolve_to_different_channels(self):
        regular = self.make_channel(
            '北京卫视', logo='/logo/beijing.png'
        )
        self.make_channel(
            '北京卫视4K', logo='/logo/beijing4k.png', enabled=False
        )
        self.add_programme(regular, '北京卫视新闻')

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '北京卫视')
        self.assertIn('北京卫视新闻', [row['title'] for row in payload['epg_data']])
        self.assertEqual(
            payload['icon'],
            'http://testserver/logo/beijing4k.png',
        )

    def test_xmltv_catalog_supplies_format_specific_logo(self):
        regular = self.make_channel('北京卫视')
        self.add_programme(regular, '北京卫视新闻')
        feed = self.add_xmltv(
            'fallback-logo',
            [('regular', '北京卫视', 'https://logo.test/regular.png')],
            [(
                'regular',
                f'{self.day:%Y%m%d}090000 +0800',
                f'{self.day:%Y%m%d}100000 +0800',
                'XMLTV 北京节目',
            )],
        )
        Channel_list.objects.create(
            source='xmltv',
            out_channel_id=identifier(feed.pk, 'beijing-4k'),
            out_name='北京卫视4K',
            normalized_name=name_key('北京卫视4K'),
            logo='https://logo.test/beijing-4k.png',
            category='北京',
            is_alive=1,
        )

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '北京卫视')
        self.assertIn('北京卫视新闻', [row['title'] for row in payload['epg_data']])
        self.assertEqual(payload['icon'], 'https://logo.test/beijing-4k.png')

    def test_multiple_xmltv_snapshots_fill_missing_local_epg(self):
        yesterday = self.day - datetime.timedelta(days=1)
        local = self.make_channel('备用频道')
        # Placeholder-only local data must not block the XMLTV fallback.
        self.add_programme(local, '精彩继续')
        self.add_xmltv(
            'first-empty',
            [('backup', '备用频道', '')],
            [(
                'backup',
                f'{yesterday:%Y%m%d}100000 +0800',
                f'{yesterday:%Y%m%d}110000 +0800',
                '昨天的节目',
            )],
        )
        self.add_xmltv(
            'second-fallback',
            [('backup', '备用频道', 'https://logo.test/second.png')],
            [(
                'backup',
                f'{self.day:%Y%m%d}120000 +0800',
                f'{self.day:%Y%m%d}130000 +0800',
                'XMLTV 兜底节目',
            )],
        )

        response = self.client.get('/api/diyp/', {'ch': '备用频道'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '备用频道')
        self.assertIn('XMLTV 兜底节目', [row['title'] for row in payload['epg_data']])
        self.assertEqual(payload['icon'], 'https://logo.test/second.png')

    def test_xmltv_display_name_alias_is_searchable(self):
        self.add_xmltv(
            'aliases',
            [('cctv1', '中央电视台综合频道', 'https://logo.test/cctv1.png')],
            [(
                'cctv1',
                f'{self.day:%Y%m%d}180000 +0800',
                f'{self.day:%Y%m%d}190000 +0800',
                '新闻联播',
            )],
            aliases={'cctv1': ['CCTV1']},
        )
        result = fallback_programmes(['CCTV1'], self.day)
        self.assertIsNotNone(result)
        self.assertEqual(result['channel_name'], '中央电视台综合频道')

    def test_xmltv_fallback_priority_overrides_creation_order(self):
        older = self.add_xmltv(
            'older',
            [('same', '优先级频道', '')],
            [(
                'same',
                f'{self.day:%Y%m%d}180000 +0800',
                f'{self.day:%Y%m%d}190000 +0800',
                '普通优先级节目',
            )],
            priority=20,
        )
        newer = self.add_xmltv(
            'newer',
            [('same', '优先级频道', '')],
            [(
                'same',
                f'{self.day:%Y%m%d}180000 +0800',
                f'{self.day:%Y%m%d}190000 +0800',
                '高优先级节目',
            )],
            priority=10,
        )

        result = fallback_programmes(['优先级频道'], self.day)
        self.assertEqual(result['feed_id'], newer.pk)
        self.assertIn(
            '高优先级节目',
            [row['title'] for row in result['records']],
        )

        newer.priority = 30
        newer.save(update_fields=['priority'])
        result = fallback_programmes(['优先级频道'], self.day)
        self.assertEqual(result['feed_id'], older.pk)
        self.assertIn(
            '普通优先级节目',
            [row['title'] for row in result['records']],
        )

        older.priority = newer.priority = 15
        older.save(update_fields=['priority'])
        newer.save(update_fields=['priority'])
        result = fallback_programmes(['优先级频道'], self.day)
        self.assertEqual(result['feed_id'], older.pk)

    def test_xmltv_fallback_projects_cross_midnight_programme(self):
        yesterday = self.day - datetime.timedelta(days=1)
        self.add_xmltv(
            'cross-midnight',
            [('night', '跨日频道', '')],
            [
                (
                    'night',
                    f'{yesterday:%Y%m%d}233000 +0800',
                    f'{self.day:%Y%m%d}003000 +0800',
                    '跨日节目',
                ),
                (
                    'night',
                    f'{self.day:%Y%m%d}003000 +0800',
                    f'{self.day:%Y%m%d}013000 +0800',
                    '早间节目',
                ),
            ],
        )

        response = self.client.get(
            '/api/diyp/',
            {'ch': '跨日频道', 'date': self.day.strftime('%Y%m%d')},
        )

        self.assertEqual(response.status_code, 200)
        rows = response.json()['epg_data']
        self.assertEqual(
            [(row['start'], row['title']) for row in rows[:2]],
            [('00:00', '跨日节目'), ('00:30', '早间节目')],
        )

    def test_no_substring_fallback_to_unrelated_channel(self):
        channel = self.make_channel('北京卫视资讯')
        self.add_programme(channel, '无关节目')

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['epg_data'], [])

    def test_exact_enabled_channel_without_epg_uses_fuzzy_local_epg(self):
        base = self.set_logo(
            self.make_channel('北京卫视'), '/logo/beijing-base.png'
        )
        self.add_programme(base, '北京卫视新闻')
        self.set_logo(
            self.make_channel('北京卫视4K'), '/logo/beijing-4k.png'
        )

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '北京卫视')
        self.assertIn(
            '北京卫视新闻',
            [row['title'] for row in payload['epg_data']],
        )
        self.assertEqual(
            payload['icon'],
            'http://testserver/logo/beijing-4k.png',
        )

    def test_disabled_channel_stale_epg_is_skipped_for_enabled_base(self):
        base = self.make_channel('北京卫视')
        self.add_programme(base, '启用频道节目')
        disabled = self.set_logo(
            self.make_channel('北京卫视4K', enabled=False),
            '/logo/beijing-4k.png',
        )
        # Historical rows may remain after a channel is disabled.
        self.add_programme(disabled, '停用频道旧节目')

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '北京卫视')
        titles = [row['title'] for row in payload['epg_data']]
        self.assertIn('启用频道节目', titles)
        self.assertNotIn('停用频道旧节目', titles)
        self.assertEqual(
            payload['icon'],
            'http://testserver/logo/beijing-4k.png',
        )

    def test_local_epg_precedes_xmltv_fallback(self):
        local = self.make_channel('本地优先频道')
        self.add_programme(local, '本地真实节目')
        self.add_xmltv(
            'local-priority',
            [('backup', '本地优先频道', '')],
            [(
                'backup',
                f'{self.day:%Y%m%d}120000 +0800',
                f'{self.day:%Y%m%d}130000 +0800',
                'XMLTV 兜底节目',
            )],
        )

        response = self.client.get('/api/diyp/', {'ch': '本地优先频道'})

        titles = [row['title'] for row in response.json()['epg_data']]
        self.assertIn('本地真实节目', titles)
        self.assertNotIn('XMLTV 兜底节目', titles)

    def test_xmltv_catalog_exact_logo_precedes_fuzzy_channel_logo(self):
        base = self.set_logo(
            self.make_channel('北京卫视'), '/logo/beijing-base.png'
        )
        self.add_programme(base, '北京卫视新闻')
        feed = self.add_xmltv(
            'exact-catalog-logo',
            [('regular', '北京卫视', 'https://logo.test/regular.png')],
            [(
                'regular',
                f'{self.day:%Y%m%d}190000 +0800',
                f'{self.day:%Y%m%d}200000 +0800',
                'XMLTV 节目',
            )],
        )
        Channel_list.objects.create(
            source='xmltv',
            out_channel_id=identifier(feed.pk, 'beijing-4k'),
            out_name='北京卫视4K',
            normalized_name=name_key('北京卫视4K'),
            logo='https://logo.test/beijing-4k.png',
            category='北京',
            is_alive=1,
        )

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(
            response.json()['icon'],
            'https://logo.test/beijing-4k.png',
        )

    def test_disabled_schedule_xmltv_still_supplies_fallback_logo(self):
        base = self.make_channel('北京卫视')
        self.add_programme(base, '北京卫视新闻')
        feed = self.add_xmltv(
            'disabled-schedule-catalog',
            [
                ('regular', '北京卫视', 'https://logo.test/regular.png'),
                (
                    'beijing-4k',
                    '北京卫视4K',
                    'https://logo.test/snapshot-4k.png',
                ),
            ],
            [(
                'regular',
                f'{self.day:%Y%m%d}190000 +0800',
                f'{self.day:%Y%m%d}200000 +0800',
                'XMLTV 节目',
            )],
        )
        feed.enabled = False
        feed.save(update_fields=['enabled'])
        Channel_list.objects.create(
            source='xmltv',
            out_channel_id=identifier(feed.pk, 'beijing-4k'),
            out_name='北京卫视4K',
            normalized_name=name_key('北京卫视4K'),
            logo='https://logo.test/snapshot-4k.png',
            category='北京',
            is_alive=0,
        )

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(
            response.json()['icon'],
            'https://logo.test/snapshot-4k.png',
        )

    def test_xmltv_fallback_can_be_disabled_globally(self):
        self.make_channel('全局兜底开关')
        self.add_xmltv(
            'global-switch',
            [('backup', '全局兜底开关', '')],
            [(
                'backup',
                f'{self.day:%Y%m%d}120000 +0800',
                f'{self.day:%Y%m%d}130000 +0800',
                'XMLTV 开关节目',
            )],
        )
        config = get_config()
        config.fill_programme_gaps = False
        config.options = {
            **(config.options or {}),
            'diyp_xmltv_fallback': False,
        }
        config.save()

        disabled = self.client.get('/api/diyp/', {'ch': '全局兜底开关'})
        self.assertEqual(disabled.json()['epg_data'], [])

        config.options['diyp_xmltv_fallback'] = True
        config.save()
        enabled = self.client.get('/api/diyp/', {'ch': '全局兜底开关'})
        self.assertIn(
            'XMLTV 开关节目',
            [row['title'] for row in enabled.json()['epg_data']],
        )

    def test_xmltv_per_feed_fallback_switch_and_disabled_schedule(self):
        self.make_channel('多源开关频道')
        first = self.add_xmltv(
            'first-disabled',
            [('backup', '多源开关频道', '')],
            [(
                'backup',
                f'{self.day:%Y%m%d}120000 +0800',
                f'{self.day:%Y%m%d}130000 +0800',
                '第一来源节目',
            )],
        )
        first.diyp_fallback_enabled = False
        first.save(update_fields=['diyp_fallback_enabled'])
        second = self.add_xmltv(
            'second-schedule-disabled',
            [('backup', '多源开关频道', '')],
            [(
                'backup',
                f'{self.day:%Y%m%d}140000 +0800',
                f'{self.day:%Y%m%d}150000 +0800',
                '第二来源节目',
            )],
        )
        second.enabled = False
        second.save(update_fields=['enabled'])

        response = self.client.get('/api/diyp/', {'ch': '多源开关频道'})

        titles = [row['title'] for row in response.json()['epg_data']]
        self.assertNotIn('第一来源节目', titles)
        self.assertIn('第二来源节目', titles)

    def test_xmltv_feed_form_saves_user_agent_and_fallback_switch(self):
        from web.forms import XmltvFeedForm

        form = XmltvFeedForm({
            'name': '开关来源',
            'url': 'https://example.test/switches.xml',
            'user_agent': 'Custom-EPG-Agent/3.0',
            'schedule_mode': 'inherit',
            'schedule_times': '',
        })
        self.assertTrue(form.is_valid(), form.errors)
        feed = form.save()
        self.assertEqual(feed.user_agent, 'Custom-EPG-Agent/3.0')
        self.assertFalse(feed.diyp_fallback_enabled)
        self.assertFalse(feed.enabled)

        invalid = XmltvFeedForm({
            'name': '非法 UA',
            'url': 'https://example.test/invalid.xml',
            'user_agent': 'Bad\r\nAgent',
            'schedule_mode': 'inherit',
        }, instance=feed)
        self.assertFalse(invalid.is_valid())
        self.assertIn('user_agent', invalid.errors)

        feed.refresh_from_db()
        feed.diyp_fallback_enabled = True
        feed.save(update_fields=['diyp_fallback_enabled'])
        legacy = XmltvFeedForm({
            'name': '旧页面提交',
            'url': 'https://example.test/legacy.xml',
            'schedule_mode': 'inherit',
        }, instance=feed)
        self.assertTrue(legacy.is_valid(), legacy.errors)
        self.assertEqual(
            legacy.cleaned_data['user_agent'],
            'Custom-EPG-Agent/3.0',
        )
        self.assertTrue(legacy.cleaned_data['diyp_fallback_enabled'])

    def test_diyp_resolution_matrix(self):
        # Enabled channel with local EPG and original channel logo.
        local_a = self.set_logo(
            self.make_channel('矩阵A新闻'), '/logo/matrix-a.png'
        )
        self.add_programme(local_a, 'A本地节目')
        response = self.client.get('/api/diyp/', {'ch': '矩阵A新闻'})
        self.assertEqual(response.json()['channel_name'], '矩阵A新闻')
        self.assertIn('A本地节目', [row['title'] for row in response.json()['epg_data']])
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/matrix-a.png',
        )

        # Local EPG + custom logo mapping for a format-specific request.
        local_b = self.make_channel('矩阵B卫视')
        self.add_programme(local_b, 'B本地节目')
        LogoMapping.objects.create(
            channel_name='矩阵B卫视4K',
            logo_url='https://logo.test/matrix-b-4k.png',
        )
        response = self.client.get('/api/diyp/', {'ch': '矩阵B卫视4K'})
        self.assertEqual(response.json()['channel_name'], '矩阵B卫视')
        self.assertIn('B本地节目', [row['title'] for row in response.json()['epg_data']])
        self.assertEqual(
            response.json()['icon'],
            'https://logo.test/matrix-b-4k.png',
        )

        # Disabled format-specific channel: its own logo, EPG from enabled base.
        local_c = self.make_channel('矩阵C新闻')
        self.add_programme(local_c, 'C本地节目')
        self.set_logo(
            self.make_channel(
                '矩阵C新闻4K', enabled=False
            ),
            '/logo/matrix-c-4k.png',
        )
        response = self.client.get('/api/diyp/', {'ch': '矩阵C新闻4K'})
        self.assertEqual(response.json()['channel_name'], '矩阵C新闻')
        self.assertIn('C本地节目', [row['title'] for row in response.json()['epg_data']])
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/matrix-c-4k.png',
        )

        self.add_xmltv(
            'matrix-fallback',
            [
                ('d', '矩阵D频道', ''),
                ('e', '矩阵E频道', ''),
                ('f', '矩阵F频道', ''),
            ],
            [
                (
                    'd',
                    f'{self.day:%Y%m%d}120000 +0800',
                    f'{self.day:%Y%m%d}130000 +0800',
                    'D的XMLTV节目',
                ),
                (
                    'e',
                    f'{self.day:%Y%m%d}120000 +0800',
                    f'{self.day:%Y%m%d}130000 +0800',
                    'E的XMLTV节目',
                ),
                (
                    'f',
                    f'{self.day:%Y%m%d}120000 +0800',
                    f'{self.day:%Y%m%d}130000 +0800',
                    'F的XMLTV节目',
                ),
            ],
        )

        # Enabled channel with no local EPG: XMLTV fallback + own channel logo.
        self.set_logo(
            self.make_channel('矩阵D频道4K'),
            '/logo/matrix-d-4k.png',
        )
        response = self.client.get('/api/diyp/', {'ch': '矩阵D频道4K'})
        self.assertEqual(response.json()['channel_name'], '矩阵D频道4K')
        self.assertIn('D的XMLTV节目', [row['title'] for row in response.json()['epg_data']])
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/matrix-d-4k.png',
        )

        # Disabled channel with no local EPG: XMLTV fallback + own channel logo.
        self.set_logo(
            self.make_channel('矩阵E频道4K', enabled=False),
            '/logo/matrix-e-4k.png',
        )
        response = self.client.get('/api/diyp/', {'ch': '矩阵E频道4K'})
        self.assertEqual(response.json()['channel_name'], '矩阵E频道4K')
        self.assertIn('E的XMLTV节目', [row['title'] for row in response.json()['epg_data']])
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/matrix-e-4k.png',
        )

        # No channel row: XMLTV fallback + independent custom logo mapping.
        LogoMapping.objects.create(
            channel_name='矩阵F频道4K',
            logo_url='https://logo.test/matrix-f-4k.png',
        )
        response = self.client.get('/api/diyp/', {'ch': '矩阵F频道4K'})
        self.assertEqual(response.json()['channel_name'], '矩阵F频道')
        self.assertIn('F的XMLTV节目', [row['title'] for row in response.json()['epg_data']])
        self.assertEqual(
            response.json()['icon'],
            'https://logo.test/matrix-f-4k.png',
        )

    def test_xmltv_fuzzy_matches_format_variant_to_base_channel(self):
        self.add_xmltv(
            'fuzzy-variant',
            [('beijing', '北京卫视', 'https://logo.test/beijing.png')],
            [(
                'beijing',
                f'{self.day:%Y%m%d}190000 +0800',
                f'{self.day:%Y%m%d}200000 +0800',
                '北京卫视晚间节目',
            )],
        )

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '北京卫视')
        self.assertIn(
            '北京卫视晚间节目',
            [row['title'] for row in payload['epg_data']],
        )

    def test_xmltv_fuzzy_rejects_bare_generic_from_regional_query(self):
        self.add_xmltv(
            'generic-news',
            [('news', '新闻综合', '')],
            [(
                'news',
                f'{self.day:%Y%m%d}190000 +0800',
                f'{self.day:%Y%m%d}200000 +0800',
                '通用新闻节目',
            )],
        )

        response = self.client.get('/api/diyp/', {'ch': '邢台新闻综合'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['channel_name'], '邢台新闻综合')
        self.assertEqual(response.json()['epg_data'], [])

    def test_fuzzy_channel_logo_rejects_generic_regional_mix(self):
        self.set_logo(
            self.make_channel('成都新闻综合'),
            '/logo/chengdu-news.png',
        )

        response = self.client.get('/api/diyp/', {'ch': '新闻综合'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['icon'], '')

    def test_fuzzy_channel_logo_rejects_bare_generic_for_regional_query(self):
        self.set_logo(
            self.make_channel('新闻综合'),
            '/logo/generic-news.png',
        )

        response = self.client.get('/api/diyp/', {'ch': '邢台新闻综合'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['channel_name'], '邢台新闻综合')
        self.assertEqual(response.json()['icon'], '')

    def test_xmltv_fuzzy_prefix_prefers_shortest_channel_name(self):
        self.add_xmltv(
            'fuzzy-prefix',
            [
                ('short', 'CCTV1', ''),
                ('long', 'CCTV1综合', ''),
            ],
            [
                (
                    'short',
                    f'{self.day:%Y%m%d}100000 +0800',
                    f'{self.day:%Y%m%d}110000 +0800',
                    '短名节目',
                ),
                (
                    'long',
                    f'{self.day:%Y%m%d}100000 +0800',
                    f'{self.day:%Y%m%d}110000 +0800',
                    '长名节目',
                ),
            ],
        )

        response = self.client.get('/api/diyp/', {'ch': 'CCTV'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], 'CCTV1')
        self.assertIn('短名节目', [row['title'] for row in payload['epg_data']])

    def test_xmltv_history_preserves_previous_days_after_refresh(self):
        older = self.day - datetime.timedelta(days=2)
        feed = self.add_xmltv(
            'retained-history',
            [('retained', '保留频道', '')],
            [
                (
                    'retained',
                    f'{older:%Y%m%d}100000 +0800',
                    f'{older:%Y%m%d}110000 +0800',
                    '两天前的节目',
                ),
                (
                    'retained',
                    f'{self.day:%Y%m%d}100000 +0800',
                    f'{self.day:%Y%m%d}110000 +0800',
                    '旧版今日节目',
                ),
            ],
        )
        history = history_path(feed.pk)
        build_history(
            feed.pk,
            feed.url,
            self.data / 'xmltv' / feed.snapshot / 'index.sqlite3',
            7,
            history,
        )
        next_generation = f'{feed.pk}-{uuid.uuid4().hex}'
        next_root = self.data / 'xmltv' / next_generation
        next_root.mkdir(parents=True)
        xml = next_root / 'source.xml'
        xml.write_text(
            f'<tv><channel id="retained"><display-name>保留频道</display-name></channel>'
            f'<programme channel="retained" start="{self.day:%Y%m%d}100000 +0800" '
            f'stop="{self.day:%Y%m%d}110000 +0800"><title>今天的节目</title></programme></tv>',
            encoding='utf-8',
        )
        build_index(xml, next_root / 'index.sqlite3', feed.pk)
        updated = self.data / 'xmltv' / 'history-update.sqlite3'
        build_history(
            feed.pk,
            feed.url,
            next_root / 'index.sqlite3',
            7,
            updated,
        )
        os.replace(updated, history)
        feed.snapshot = next_generation
        feed.save(update_fields=['snapshot'])

        response = self.client.get('/api/diyp/', {
            'ch': '保留频道',
            'date': older.strftime('%Y%m%d'),
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            '两天前的节目',
            [row['title'] for row in response.json()['epg_data']],
        )
        today_response = self.client.get('/api/diyp/', {
            'ch': '保留频道',
            'date': self.day.strftime('%Y%m%d'),
        })
        today_titles = [
            row['title'] for row in today_response.json()['epg_data']
        ]
        self.assertIn('今天的节目', today_titles)
        self.assertNotIn('旧版今日节目', today_titles)

    def test_xmltv_history_prunes_days_outside_retention(self):
        old_day = self.day - datetime.timedelta(days=2)
        feed = self.add_xmltv(
            'retained-prune',
            [('prune', '清理频道', '')],
            [
                (
                    'prune',
                    f'{old_day:%Y%m%d}100000 +0800',
                    f'{old_day:%Y%m%d}110000 +0800',
                    '旧节目',
                ),
                (
                    'prune',
                    f'{self.day:%Y%m%d}100000 +0800',
                    f'{self.day:%Y%m%d}110000 +0800',
                    '今天节目',
                ),
            ],
        )
        history = history_path(feed.pk)
        build_history(
            feed.pk,
            feed.url,
            self.data / 'xmltv' / feed.snapshot / 'index.sqlite3',
            1,
            history,
        )
        with sqlite3.connect(history) as db:
            dates = [
                row[0] for row in db.execute(
                    'SELECT DISTINCT date FROM programmes ORDER BY date'
                )
            ]
        self.assertEqual(dates, [self.day.isoformat()])

    def test_xmltv_history_resets_when_source_url_changes(self):
        old_day = self.day - datetime.timedelta(days=1)
        feed = self.add_xmltv(
            'url-history',
            [('source', '换址频道', '')],
            [
                (
                    'source',
                    f'{old_day:%Y%m%d}100000 +0800',
                    f'{old_day:%Y%m%d}110000 +0800',
                    '旧地址昨日节目',
                ),
                (
                    'source',
                    f'{self.day:%Y%m%d}100000 +0800',
                    f'{self.day:%Y%m%d}110000 +0800',
                    '旧地址今日节目',
                ),
            ],
        )
        history = history_path(feed.pk)
        build_history(
            feed.pk,
            feed.url,
            self.data / 'xmltv' / feed.snapshot / 'index.sqlite3',
            7,
            history,
        )
        next_generation = f'{feed.pk}-{uuid.uuid4().hex}'
        next_root = self.data / 'xmltv' / next_generation
        next_root.mkdir(parents=True)
        xml = next_root / 'source.xml'
        xml.write_text(
            f'<tv><channel id="source"><display-name>换址频道</display-name></channel>'
            f'<programme channel="source" start="{self.day:%Y%m%d}120000 +0800" '
            f'stop="{self.day:%Y%m%d}130000 +0800">'
            f'<title>新地址今日节目</title></programme></tv>',
            encoding='utf-8',
        )
        build_index(xml, next_root / 'index.sqlite3', feed.pk)
        new_url = f'https://example.test/new-{uuid.uuid4().hex}.xml'
        updated = self.data / 'xmltv' / 'history-url-change.sqlite3'
        build_history(
            feed.pk,
            new_url,
            next_root / 'index.sqlite3',
            7,
            updated,
        )
        os.replace(updated, history)
        feed.url = new_url
        feed.snapshot = next_generation
        feed.save(update_fields=['url', 'snapshot'])
        config = get_config()
        config.fill_programme_gaps = False
        config.save()

        old_response = self.client.get('/api/diyp/', {
            'ch': '换址频道',
            'date': old_day.strftime('%Y%m%d'),
        })
        today_response = self.client.get('/api/diyp/', {
            'ch': '换址频道',
            'date': self.day.strftime('%Y%m%d'),
        })

        self.assertEqual(old_response.json()['epg_data'], [])
        titles = [
            row['title'] for row in today_response.json()['epg_data']
        ]
        self.assertIn('新地址今日节目', titles)
        self.assertNotIn('旧地址今日节目', titles)

    def test_xmltv_history_replaces_today_and_future_programmes(self):
        tomorrow = self.day + datetime.timedelta(days=1)
        future = self.day + datetime.timedelta(days=2)
        feed = self.add_xmltv(
            'future-refresh',
            [('future', '未来频道', '')],
            [
                (
                    'future',
                    f'{self.day:%Y%m%d}100000 +0800',
                    f'{self.day:%Y%m%d}110000 +0800',
                    '旧今天节目',
                ),
                (
                    'future',
                    f'{tomorrow:%Y%m%d}100000 +0800',
                    f'{tomorrow:%Y%m%d}110000 +0800',
                    '将被删除的明天节目',
                ),
                (
                    'future',
                    f'{future:%Y%m%d}100000 +0800',
                    f'{future:%Y%m%d}110000 +0800',
                    '旧未来节目',
                ),
            ],
        )
        history = history_path(feed.pk)
        build_history(
            feed.pk,
            feed.url,
            self.data / 'xmltv' / feed.snapshot / 'index.sqlite3',
            7,
            history,
        )
        next_generation = f'{feed.pk}-{uuid.uuid4().hex}'
        next_root = self.data / 'xmltv' / next_generation
        next_root.mkdir(parents=True)
        xml = next_root / 'source.xml'
        xml.write_text(
            f'<tv><channel id="future"><display-name>未来频道</display-name></channel>'
            f'<programme channel="future" start="{self.day:%Y%m%d}120000 +0800" '
            f'stop="{self.day:%Y%m%d}130000 +0800"><title>新今天节目</title></programme>'
            f'<programme channel="future" start="{future:%Y%m%d}120000 +0800" '
            f'stop="{future:%Y%m%d}130000 +0800"><title>新未来节目</title></programme></tv>',
            encoding='utf-8',
        )
        build_index(xml, next_root / 'index.sqlite3', feed.pk)
        updated = self.data / 'xmltv' / 'history-future.sqlite3'
        build_history(
            feed.pk,
            feed.url,
            next_root / 'index.sqlite3',
            7,
            updated,
        )
        os.replace(updated, history)
        feed.snapshot = next_generation
        feed.save(update_fields=['snapshot'])

        today_response = self.client.get('/api/diyp/', {
            'ch': '未来频道',
            'date': self.day.strftime('%Y%m%d'),
        })
        future_response = self.client.get('/api/diyp/', {
            'ch': '未来频道',
            'date': future.strftime('%Y%m%d'),
        })
        tomorrow_response = self.client.get('/api/diyp/', {
            'ch': '未来频道',
            'date': tomorrow.strftime('%Y%m%d'),
        })

        self.assertIn(
            '新今天节目',
            [row['title'] for row in today_response.json()['epg_data']],
        )
        self.assertNotIn(
            '旧今天节目',
            [row['title'] for row in today_response.json()['epg_data']],
        )
        self.assertIn(
            '新未来节目',
            [row['title'] for row in future_response.json()['epg_data']],
        )
        self.assertNotIn(
            '旧未来节目',
            [row['title'] for row in future_response.json()['epg_data']],
        )
        self.assertEqual(tomorrow_response.json()['epg_data'], [])
