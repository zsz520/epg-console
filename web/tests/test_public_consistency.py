import datetime
from unittest.mock import patch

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
