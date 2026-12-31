import datetime
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from web.channel_inspection import inspect
from web.models import Channel, Epg
from web.public_status import sparse_programmes
from web.runtime_config import get_config


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class PublicConsistencyTests(TestCase):
    def setUp(self):
        self.config = get_config()
        self.config.options = {'diyp_rate_limit_enabled': False}
        self.config.save()
        self.channel = self.create_channel('one', '央视')
        self.day = timezone.localdate()
        self.start = timezone.make_aware(datetime.datetime.combine(self.day, datetime.time.min))

    def create_channel(self, identity, group):
        return Channel.objects.create(name=identity, tvg_name='CCTV1', tvg_id=identity, sort=group,
                                      source='cctv', channel_id=f'<cctv:{identity}>', ineed=1, has_epg=1)

    def programme(self, begin, stop, title):
        start = self.start + datetime.timedelta(minutes=begin)
        Epg.objects.create(channel_id=str(self.channel.pk), title=title, program_date=start.date(),
                           starttime=start, endtime=self.start + datetime.timedelta(minutes=stop), source='cctv')

    def test_placeholder_only_day_has_no_live_card_or_programme_count(self):
        self.programme(-60, 0, '昨天的节目')
        self.programme(0, 1440, '精彩继续')
        listing = self.client.get('/web/', {'status': 'missing'})
        self.assertEqual(listing.context['epg_no'], 0)
        self.assertEqual(listing.context['channels'][0].public_programme_count, 0)
        response = self.client.get(f'/web/channel/{self.channel.pk}/')
        self.assertIsNone(response.context['on_air_programme'])
        self.assertEqual(response.context['programme_count'], 0)
        self.assertContains(response, '暂无节目单')

    def test_on_air_card_links_to_current_programme_row(self):
        Epg.objects.create(
            channel_id=str(self.channel.pk),
            program_date=self.day,
            starttime=self.start,
            endtime=self.start + datetime.timedelta(days=1),
            title='全天直播',
            descr='',
            source='cctv',
        )
        response = self.client.get(
            reverse('public-channel', args=[self.channel.pk])
        )
        self.assertIsNotNone(response.context['on_air_programme'])
        self.assertContains(response, 'href="#on-air-programme"')
        self.assertContains(response, 'id="on-air-programme"')

    def test_date_tabs_follow_configured_history_and_future_days(self):
        self.config.options = {
            **(self.config.options or {}),
            'preview_past_days': 2,
            'preview_future_days': 2,
            'retain_days': 7,
            'crawl_days': 2,
        }
        self.config.save()
        offsets = (-3, -2, 0, 1, 2)
        for offset in offsets:
            start = self.start + datetime.timedelta(days=offset)
            Epg.objects.create(
                channel_id=str(self.channel.pk),
                program_date=start.date(),
                starttime=start,
                endtime=start + datetime.timedelta(hours=1),
                title=f'节目 {offset}',
                descr='',
                source='cctv',
            )
        response = self.client.get(
            reverse('public-channel', args=[self.channel.pk])
        )
        dates = [item['day'] for item in response.context['date_tabs']]
        self.assertEqual(
            dates,
            [
                self.day - datetime.timedelta(days=2),
                self.day,
                self.day + datetime.timedelta(days=1),
                self.day + datetime.timedelta(days=2),
            ],
        )
        self.assertNotIn(self.day - datetime.timedelta(days=1), dates)
        self.assertNotIn(self.day - datetime.timedelta(days=3), dates)
        self.assertNotIn(self.day + datetime.timedelta(days=3), dates)

    def test_carry_in_counts_for_coverage_but_not_todays_starts(self):
        self.programme(-60, 60, '跨日节目')
        self.programme(60, 1439, '今天的节目')
        page = self.client.get('/web/')
        self.assertEqual(page.context['epg_no'], 1)
        self.assertEqual(page.context['channels'][0].public_programme_count, 1)
        self.assertEqual(self.client.get(f'/web/channel/{self.channel.pk}/').context['programme_count'], 2)
        self.assertEqual(self.client.get('/web/?status=incomplete').context['visible_channel_count'], 0)
        kinds = {row['kind'] for row in inspect(None).issues}
        self.assertFalse(kinds & {'gap', 'missing', 'overlap'})

    def test_only_actual_cross_midnight_programmes_are_carried_into_next_day(self):
        from web.programmes import project

        records = [
            {
                'channel_id': self.channel.pk,
                'starttime': self.start - datetime.timedelta(minutes=60),
                'endtime': self.start - datetime.timedelta(minutes=30),
                'title': '昨晚最后一条',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(minutes=60),
                'endtime': self.start + datetime.timedelta(minutes=120),
                'title': '今天第一条',
                'desc': '',
            },
        ]
        rows = project(
            records,
            split=True,
            fill=False,
            midnight_fill=False,
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual([row['title'] for row in rows], ['今天第一条'])
        self.assertFalse(any(row.get('carry_in') for row in rows))

        crossing = [{
            'channel_id': self.channel.pk,
            'starttime': self.start - datetime.timedelta(minutes=60),
            'endtime': self.start + datetime.timedelta(minutes=60),
            'title': '真正跨日节目',
            'desc': '',
        }] + records[1:]
        rows = project(
            crossing,
            split=True,
            fill=False,
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual([row['title'] for row in rows], ['真正跨日节目', '今天第一条'])
        self.assertTrue(rows[0]['carry_in'])
        self.assertEqual(rows[0]['starttime'], self.start)
        self.assertEqual(rows[0]['endtime'], self.start + datetime.timedelta(minutes=60))

    def test_invisible_midnight_fragments_are_not_exposed(self):
        from web.programmes import format_day, project

        records = [
            {
                'channel_id': self.channel.pk,
                'starttime': self.start - datetime.timedelta(minutes=30, seconds=10),
                'endtime': self.start + datetime.timedelta(seconds=8),
                'title': '侦察英雄(26)',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(seconds=8),
                'endtime': self.start + datetime.timedelta(minutes=25, seconds=9),
                'title': '贵州新闻联播',
                'desc': '',
            },
        ]
        rows = project(
            records,
            split=True,
            fill=False,
            midnight_fill=True,
            gap_title='精彩继续',
            midnight_title='开始',
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual([row['title'] for row in rows], ['贵州新闻联播'])
        self.assertFalse(any(row.get('carry_in') or row.get('inferred_end') for row in rows))
        self.assertEqual(rows[0]['starttime'], self.start + datetime.timedelta(seconds=8))
        self.assertEqual(
            rows[0]['endtime'],
            self.start + datetime.timedelta(minutes=25, seconds=9),
        )

        formatted = format_day(
            records,
            self.day,
            channel_id=self.channel.pk,
            config=self.config,
        )
        self.assertEqual(formatted[0]['title'], '贵州新闻联播')
        self.assertEqual((formatted[0]['starttime'], formatted[0]['endtime']), ('00:00', '00:25'))
        self.assertFalse(any(row['starttime'] == row['endtime'] for row in formatted))

    def test_missing_end_time_is_not_inferred_across_days(self):
        from web.programmes import prepare, project

        records = [
            {
                'channel_id': self.channel.pk,
                'starttime': self.start - datetime.timedelta(hours=1, minutes=5),
                'endtime': None,
                'title': '昨晚末档',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(days=1, hours=11),
                'endtime': self.start + datetime.timedelta(days=1, hours=12),
                'title': '次日第一档',
                'desc': '',
            },
        ]
        prepared = prepare(records)
        self.assertIsNone(prepared[0]['endtime'])
        self.assertFalse(prepared[0].get('inferred_end'))

        rows = project(
            records,
            split=True,
            fill=False,
            midnight_fill=True,
            gap_title='精彩继续',
            midnight_title='开始',
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(rows, [])

        ranged = project(
            records,
            split=True,
            fill=False,
            midnight_fill=True,
            gap_title='精彩继续',
            midnight_title='开始',
            date_range=(self.day, self.day + datetime.timedelta(days=1)),
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(
            [(row['title'], row['starttime'], row['endtime']) for row in ranged],
            [
                (
                    '开始',
                    self.start + datetime.timedelta(days=1),
                    self.start + datetime.timedelta(days=1, hours=11),
                ),
                (
                    '次日第一档',
                    self.start + datetime.timedelta(days=1, hours=11),
                    self.start + datetime.timedelta(days=1, hours=12),
                ),
            ],
        )

        same_day = [
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(hours=10),
                'endtime': None,
                'title': '当天第一档',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(hours=11),
                'endtime': self.start + datetime.timedelta(hours=12),
                'title': '当天第二档',
                'desc': '',
            },
        ]
        prepared_same_day = prepare(same_day)
        self.assertEqual(
            prepared_same_day[0]['endtime'],
            self.start + datetime.timedelta(hours=11),
        )
        self.assertTrue(prepared_same_day[0]['inferred_end'])

    def test_sub_minute_programme_does_not_display_as_zero_length(self):
        from web.programmes import project

        records = [
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(seconds=8),
                'endtime': self.start + datetime.timedelta(seconds=50),
                'title': '不足一分钟的节目',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(minutes=1),
                'endtime': self.start + datetime.timedelta(hours=1),
                'title': '正常节目',
                'desc': '',
            },
        ]
        rows = project(
            records,
            split=True,
            fill=False,
            midnight_fill=False,
            gap_title='精彩继续',
            midnight_title='开始',
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual([row['title'] for row in rows], ['正常节目'])

    def test_missing_first_morning_slot_uses_start_placeholder_only_once(self):
        from web.programmes import project

        records = [
            {
                'channel_id': self.channel.pk,
                'starttime': self.start - datetime.timedelta(minutes=60),
                'endtime': self.start - datetime.timedelta(minutes=30),
                'title': '昨晚正常结束的节目',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(minutes=60),
                'endtime': self.start + datetime.timedelta(minutes=120),
                'title': '今天第一条',
                'desc': '',
            },
            {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(minutes=180),
                'endtime': self.start + datetime.timedelta(minutes=240),
                'title': '今天第二条',
                'desc': '',
            },
        ]
        rows = project(
            records,
            split=True,
            fill=True,
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(
            [(row['title'], row['starttime'], row['endtime']) for row in rows],
            [
                ('开始', self.start, self.start + datetime.timedelta(minutes=60)),
                ('今天第一条', self.start + datetime.timedelta(minutes=60),
                 self.start + datetime.timedelta(minutes=120)),
                ('精彩继续', self.start + datetime.timedelta(minutes=120),
                 self.start + datetime.timedelta(minutes=180)),
                ('今天第二条', self.start + datetime.timedelta(minutes=180),
                 self.start + datetime.timedelta(minutes=240)),
                ('精彩继续', self.start + datetime.timedelta(minutes=240),
                 self.start + datetime.timedelta(hours=23, minutes=59, seconds=59)),
            ],
        )
        self.assertTrue(rows[0]['gap_filler'])
        self.assertEqual([row['title'] for row in rows].count('开始'), 1)

        custom = project(
            records,
            split=True,
            fill=True,
            midnight_fill=True,
            gap_title='休息',
            midnight_title='开场',
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(
            [row['title'] for row in custom],
            ['开场', '今天第一条', '休息', '今天第二条', '休息'],
        )
        midnight_only = project(
            records,
            split=True,
            fill=False,
            midnight_fill=True,
            gap_title='休息',
            midnight_title='开场',
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(
            [row['title'] for row in midnight_only],
            ['开场', '今天第一条', '今天第二条'],
        )
        no_midnight = project(
            records,
            split=True,
            fill=True,
            midnight_fill=False,
            gap_title='休息',
            midnight_title='开场',
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(
            [row['title'] for row in no_midnight],
            ['今天第一条', '休息', '今天第二条', '休息'],
        )

        crossing = [{
            'channel_id': self.channel.pk,
            'starttime': self.start - datetime.timedelta(minutes=60),
            'endtime': self.start + datetime.timedelta(minutes=30),
            'title': '真正跨日节目',
            'desc': '',
        }] + records[1:]
        rows = project(
            crossing,
            split=True,
            fill=True,
            date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertEqual(rows[0]['title'], '真正跨日节目')
        self.assertFalse(any(row['title'] == '开始' for row in rows))

    def test_gap_fill_settings_defaults_and_custom_values(self):
        from web.options import options
        from web.settings_form import SettingsForm

        opts = options(self.config)
        self.assertEqual(opts['gap_filler_title'], '精彩继续')
        self.assertTrue(opts['fill_midnight_start'])
        self.assertEqual(opts['midnight_start_title'], '开始')
        form = SettingsForm(
            {
                'task_timeout_seconds': 3600,
                'source_timeout_seconds': 120,
                '_gap_settings_version': '1',
                'gap_filler_title': '休息',
                'fill_midnight_start': 'on',
                'midnight_start_title': '开场',
            },
            instance=self.config,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        opts = options(saved)
        self.assertEqual(opts['gap_filler_title'], '休息')
        self.assertTrue(opts['fill_midnight_start'])
        self.assertEqual(opts['midnight_start_title'], '开场')

    def test_completion_reasons_name_each_completion_type(self):
        from web.programmes import completion_reasons, project

        def record(hour, end_hour, title):
            return {
                'channel_id': self.channel.pk,
                'starttime': self.start + datetime.timedelta(hours=hour),
                'endtime': (
                    self.start + datetime.timedelta(hours=end_hour)
                    if end_hour is not None else None
                ),
                'title': title,
                'desc': '',
            }

        rows = project(
            [record(1, 2, '节目一'), record(3.5, 4, '节目二')],
            split=True, fill=True, date=self.day,
            channel_ids=[self.channel.pk],
        )
        notes = {
            row.get('fill_reason'): completion_reasons(row)
            for row in rows if row.get('gap_filler')
        }
        self.assertIn('凌晨首档缺失', notes['midnight'][0])
        self.assertIn('普通时段缺失', notes['gap'][0])
        self.assertIn('当天末尾缺失', notes['tail'][0])

        missing = project(
            [record(10, None, '缺结束时间')],
            split=True, fill=False, date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertTrue(any(
            '缺少结束时间：已按当天 23:59 补全' in note
            for note in completion_reasons(missing[-1])
        ))
        middle_missing = project(
            [record(10, None, '缺结束中间'), record(11, 12, '后续节目')],
            split=True, fill=False, date=self.day,
            channel_ids=[self.channel.pk],
        )
        middle_row = next(
            row for row in middle_missing if row.get('title') == '缺结束中间'
        )
        self.assertTrue(any(
            '缺少结束时间：已按下一条节目开始时间推定' in note
            for note in completion_reasons(middle_row)
        ))
        crossing = project(
            [record(-1, 0.5, '跨午夜节目')],
            split=True, fill=False, date=self.day,
            channel_ids=[self.channel.pk],
        )
        self.assertTrue(any(
            '跨午夜衔接' in note
            for note in completion_reasons(crossing[0])
        ))

    def test_public_completion_notes_toggle(self):
        Epg.objects.create(
            channel_id=str(self.channel.pk), program_date=self.day,
            starttime=self.start + datetime.timedelta(hours=23),
            endtime=None, title='缺结束时间', descr='', source='cctv',
        )
        # Visitors do not see completion explanations by default.
        response = self.client.get(reverse('public-channel', args=[self.channel.pk]))
        self.assertNotContains(response, '时间补全')
        self.assertNotContains(response, '缺少结束时间：已按当天 23:59 补全')

        self.config.options = {
            **(self.config.options or {}),
            'public_show_completion_notes': True,
        }
        self.config.save()
        response = self.client.get(reverse('public-channel', args=[self.channel.pk]))
        self.assertContains(response, '时间补全')
        self.assertContains(response, '缺少结束时间：已按当天 23:59 补全')

        self.config.options['public_show_completion_notes'] = False
        self.config.save()
        response = self.client.get(reverse('public-channel', args=[self.channel.pk]))
        self.assertNotContains(response, '时间补全')
        self.assertNotContains(response, '缺少结束时间：已按当天 23:59 补全')
        self.assertContains(response, '缺结束时间')

        staff = get_user_model().objects.create_user('completion-staff', is_staff=True)
        self.client.force_login(staff)
        response = self.client.get(reverse('public-channel', args=[self.channel.pk]))
        self.assertContains(response, '时间补全')
        self.assertContains(response, '缺少结束时间：已按当天 23:59 补全')
        self.client.logout()

        regular = get_user_model().objects.create_user('completion-visitor')
        self.client.force_login(regular)
        response = self.client.get(reverse('public-channel', args=[self.channel.pk]))
        self.assertNotContains(response, '时间补全')

    def test_completion_notes_setting_defaults_and_old_form_preservation(self):
        from web.options import options
        from web.settings_form import SettingsForm

        self.assertFalse(options(self.config)['public_show_completion_notes'])
        self.config.options = {
            **(self.config.options or {}),
            'public_show_completion_notes': True,
        }
        self.config.save()
        old = SettingsForm({
            '_settings_full': '1', '_settings_version': '8',
            'task_timeout_seconds': 3600, 'source_timeout_seconds': 120,
        }, instance=self.config)
        self.assertTrue(old.is_valid(), old.errors)
        self.assertTrue(old.cleaned_data['public_show_completion_notes'])

        unchecked = SettingsForm({
            '_settings_full': '1', '_settings_version': '8',
            '_public_completion_version': '1',
            'task_timeout_seconds': 3600, 'source_timeout_seconds': 120,
        }, instance=self.config)
        self.assertTrue(unchecked.is_valid(), unchecked.errors)
        self.assertFalse(unchecked.cleaned_data['public_show_completion_notes'])

    def test_single_programme_day_is_flagged_as_sparse_anomaly(self):
        self.programme(0, 90, '仅一条兜底节目')
        sparse = sparse_programmes(self.day, 1)
        self.assertEqual([(item['channel'].pk, item['count']) for item in sparse],
                         [(self.channel.pk, 1)])
        self.assertEqual(sparse_programmes(self.day, 0), [])
        report = inspect(None)
        sparse_issues = [row for row in report.issues if row['kind'] == 'sparse']
        self.assertEqual(len(sparse_issues), 1)
        self.assertIn('仅有 1 条', sparse_issues[0]['message'])
        self.programme(90, 180, '第二条节目')
        self.assertEqual(sparse_programmes(self.day, 1), [])
        self.assertNotIn('sparse', {row['kind'] for row in inspect(None).issues})

    def test_visitors_only_match_visible_exact_names_even_with_duplicate_tvg_name(self):
        visible = self.create_channel('two', '公开')
        self.config.options.update(public_visible_categories=['公开'], public_show_logos=False)
        self.config.save()
        self.assertNotContains(self.client.get('/web/'), 'data-column="logo"')
        response = self.client.get(reverse('public-channel', args=[visible.pk]))
        self.assertEqual(response.context['channel'].pk, visible.pk)
        with patch('web.models.Epg.get_single_epg') as schedule:
            self.assertEqual(self.client.get(reverse('public-channel', args=[self.channel.pk])).status_code, 404)
            schedule.assert_not_called()

    def test_mixed_case_group_is_not_granted_by_sqlite_like(self):
        self.create_channel('private', 'CHC|隐藏')
        self.config.options.update(public_visible_categories=['chc'])
        self.config.save()
        self.assertEqual(self.client.get('/web/').context['visible_channel_count'], 0)

    def test_root_and_legacy_web_api_expose_nothing(self):
        root = self.client.get('/')
        self.assertEqual(root.status_code, 404)
        self.assertEqual(root.content, b'')
        for url in ('/api/web/', '/api/web/?channel_id=' + '9' * 19):
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_relative_logo_without_local_prefix_is_reported(self):
        self.channel.logo = 'not-a-logo'
        self.channel.save()
        self.assertIn('logo', {row['kind'] for row in inspect(None).issues})

    def test_remote_logo_with_logo_path_is_not_checked_as_local_file(self):
        self.channel.logo = 'https://example.invalid/logo/remote.png'
        self.channel.save()
        self.assertNotIn('logo_file', {row['kind'] for row in inspect(None).issues})

    def test_regex_is_after_exact_and_before_cleanup(self):
        alias = self.create_channel('two', '卫视')
        alias.patten = r'^(CCTV1|CCTV1高清|CCTV5\+)$'
        alias.save()
        self.assertEqual(self.client.get('/epg/?ch=CCTV1').json()['channel_name'], 'one')
        self.assertEqual(self.client.get('/epg/', {'ch': 'CCTV1高清'}).json()['channel_name'], 'two')
        for name in ('CCTV5+', 'CCTV5%2B'):
            self.assertEqual(self.client.get('/epg/?ch=' + name).json()['channel_name'], 'two')
        self.channel.patten = '高清'
        self.channel.save()
        self.assertEqual(self.client.get('/epg/', {'ch': 'CCTV1高清'}).status_code, 409)
        self.config.options.update(diyp_regex_enabled=False)
        self.config.save()
        self.assertEqual(self.client.get('/epg/', {'ch': 'CCTV1高清'}).json()['channel_name'], 'one')

    def test_diyp_uses_only_short_epg_path(self):
        self.assertEqual(
            self.client.get('/epg/', {'ch': 'CCTV1'}).status_code,
            200,
        )
        self.assertEqual(
            self.client.get('/api/diyp/', {'ch': 'CCTV1'}).status_code,
            404,
        )
        self.assertEqual(self.client.get('/download/all.xml').status_code, 404)
