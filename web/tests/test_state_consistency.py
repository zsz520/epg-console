import datetime
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import MagicMock, patch

from django.test import TestCase, override_settings
from django.utils import timezone

from web.models import Channel, ChannelEmptyDay, CrawlFailure, Epg, Task, XmltvFeed
from web.runtime_config import get_config


class StateConsistencyTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate()
        config = get_config()
        config.options = {'crawl_days': 1, 'retries': 1, 'fetch_previous_day': False,
                          'auto_disable_empty_channels': True}
        config.save()
        self.channel = Channel.objects.create(name='state-test', tvg_name='state-test',
            tvg_id='state-test', sort='测试', source='cctv', channel_id='<cctv:cctv1>',
            ineed=1, has_epg=1)

    def result(self, title='old-source-result'):
        start = timezone.make_aware(datetime.datetime.combine(self.day, datetime.time(12)))
        return {'source': 'cctv', 'epgs': [{'channel_id': self.channel.pk,
            'starttime': start, 'endtime': start + datetime.timedelta(hours=1),
            'program_date': self.day, 'title': title, 'desc': ''}]}

    def change_mapping(self):
        Channel.objects.filter(pk=self.channel.pk).update(channel_id='<cctv:cctv2>')

    def test_ingest_rejects_results_for_an_older_channel_mapping(self):
        from web.ingest import save_programmes
        save_programmes(self.channel, self.result('preserved'))
        self.change_mapping()
        with self.assertRaises(ValueError):
            save_programmes(self.channel, self.result())
        self.assertTrue(Epg.objects.filter(title='preserved').exists())
        self.assertFalse(Epg.objects.filter(title='old-source-result').exists())

    def test_epg_task_skips_results_after_channel_configuration_changes(self):
        from web.task_runner import main
        task = Task.objects.create(kind='epg', status='running', started_at=timezone.now(),
                                   params={'channel_ids': [self.channel.pk]})

        def job(*args, **kwargs):
            def fetch():
                self.change_mapping()
                return self.result()
            return fetch

        # Deliver the result in the caller thread; the production scheduler is
        # independently tested with real subprocesses and file-backed SQLite.
        def run(jobs, timeout, callback, **kwargs):
            for index, (_, label, operation) in enumerate(jobs):
                callback(index, label, operation(), '', 0)

        with patch('web.source_concurrency.channel_job', side_effect=job), \
                patch('web.source_concurrency.run_jobs', side_effect=run), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), patch('crawl.crawl.gen_test_m3u'):
            main(task.pk)
        task.refresh_from_db()
        self.assertFalse(Epg.objects.filter(channel_id=str(self.channel.pk)).exists())
        self.assertEqual(task.status, 'partial')
        self.assertEqual(task.details[0]['status'], 'skipped')
        self.assertFalse(CrawlFailure.objects.filter(channel=self.channel).exists())

    def test_retry_skips_a_mapping_changed_during_the_request(self):
        from web.failures import run
        failure = CrawlFailure.objects.create(channel=self.channel, program_date=self.day)
        task = Task.objects.create(kind='retry', params={'failure_ids': [failure.pk]})

        def fetch(*args, **kwargs):
            self.change_mapping()
            return self.result()

        with patch('crawl.crawl.get_epg', side_effect=fetch), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'):
            run(task)
        task.refresh_from_db()
        self.assertFalse(Epg.objects.filter(channel_id=str(self.channel.pk)).exists())
        self.assertEqual(task.status, 'success')
        self.assertIn('0/0', task.summary)
        self.assertIn('跳过 1', task.summary)

    def test_mapping_change_resets_exhausted_auto_retry_budget(self):
        failure = CrawlFailure.objects.create(channel=self.channel, program_date=self.day,
            auto_attempts=3, attempts=7, next_retry=timezone.now() + datetime.timedelta(days=1))
        self.channel.channel_id = '<cctv:cctv2>'
        self.channel.save()
        failure.refresh_from_db()
        self.assertEqual(failure.auto_attempts, 0)
        self.assertEqual(failure.attempts, 7)
        self.assertLessEqual(failure.next_retry, timezone.now())

    def test_label_change_preserves_auto_retry_budget(self):
        failure = CrawlFailure.objects.create(channel=self.channel, program_date=self.day, auto_attempts=3)
        self.channel.name = 'renamed'
        self.channel.save()
        failure.refresh_from_db()
        self.assertEqual(failure.auto_attempts, 3)

    def test_reenabling_channel_resets_auto_retry_budget(self):
        failure = CrawlFailure.objects.create(channel=self.channel, program_date=self.day, auto_attempts=3)
        self.channel.ineed = 0
        self.channel.save()
        failure.refresh_from_db()
        self.assertEqual(failure.auto_attempts, 3)
        self.channel.ineed = 1
        self.channel.save()
        failure.refresh_from_db()
        self.assertEqual(failure.auto_attempts, 0)

    def test_ingest_rejects_results_after_either_enable_flag_is_disabled(self):
        from web.ingest import save_programmes
        for field in ('ineed', 'has_epg'):
            with self.subTest(field=field):
                Channel.objects.filter(pk=self.channel.pk).update(**{field: 0})
                try:
                    with self.assertRaises(ValueError):
                        save_programmes(self.channel, self.result())
                finally:
                    Channel.objects.filter(pk=self.channel.pk).update(**{field: 1})
        self.assertFalse(Epg.objects.filter(channel_id=str(self.channel.pk)).exists())

    def test_stale_results_do_not_create_empty_evidence_or_failure_records(self):
        from web.empty_channels import record
        from web.failures import failed
        self.change_mapping()
        record(self.channel, self.day, {'epgs': [], 'all_sources_empty': True})
        failed(self.channel, self.day, 'old request failed')
        self.assertFalse(ChannelEmptyDay.objects.filter(channel=self.channel).exists())
        self.assertFalse(CrawlFailure.objects.filter(channel=self.channel).exists())

    def test_unregistered_source_prevents_confirming_all_sources_empty(self):
        from crawl.crawl import get_epg
        self.channel.channel_id = '<cctv:cctv1><removedsource:one>'
        with patch('crawl.crawl.epg_func', return_value={'success': 0, 'epgs': [], 'ban': 0, 'msg': '暂无节目'}):
            result = get_epg(self.channel, self.day)
        self.assertFalse(result.get('all_sources_empty'))
        self.assertIn('removedsource', result['msg'])

    def test_successful_fallback_still_works_with_removed_primary(self):
        from crawl.crawl import get_epg
        from web.ingest import save_programmes
        Channel.objects.filter(pk=self.channel.pk).update(
            source='removedsource', channel_id='<removedsource:one><cctv:cctv1>')
        self.channel.refresh_from_db()
        with patch('crawl.crawl.epg_func', return_value=self.result()):
            result = get_epg(self.channel, self.day)
        self.assertTrue(result['epgs'])
        self.assertEqual(result['source'], 'cctv')
        self.assertEqual(save_programmes(self.channel, result), 1)

    def test_disabled_fallback_does_not_require_unused_sources(self):
        from crawl.crawl import get_epg
        config = get_config()
        config.options['fallback'] = False
        config.save()
        self.channel.channel_id = '<cctv:cctv1><removedsource:one>'
        with patch('crawl.crawl.epg_func', return_value={'epgs': [], 'ban': 0, 'msg': '暂无节目'}):
            result = get_epg(self.channel, self.day)
        self.assertTrue(result['all_sources_empty'])
        self.assertNotIn('removedsource', result['msg'])

    def test_missing_primary_mapping_is_configuration_error_not_empty(self):
        from crawl.crawl import get_epg
        self.channel.source = 'tvmao'
        with patch('crawl.crawl.epg_func', return_value={'epgs': [], 'ban': 0, 'msg': '暂无节目'}):
            result = get_epg(self.channel, self.day)
        self.assertFalse(result['all_sources_empty'])
        self.assertEqual(result['error_category'], 'config')

    def test_xmltv_url_change_during_download_keeps_previous_snapshot(self):
        from web.xmltv import refresh_feed
        feed = XmltvFeed.objects.create(name='state-xml', url='https://example.test/original.xml')
        xml = (f'<tv><channel id="one"><display-name>one</display-name></channel>'
               f'<programme channel="one" start="{self.day:%Y%m%d}100000 +0800" '
               f'stop="{self.day:%Y%m%d}110000 +0800"><title>show</title></programme></tv>').encode()

        def download(url, destination, **kwargs):
            Path(destination).write_bytes(xml)
            kwargs['validate']()
            XmltvFeed.objects.filter(pk=feed.pk).update(url='https://example.test/changed.xml')

        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder), \
                patch('web.xmltv.download', side_effect=download):
            with self.assertRaises(ValueError):
                refresh_feed(feed.pk)
            self.assertFalse(list((Path(folder) / 'xmltv').glob(f'{feed.pk}-*')))
        feed.refresh_from_db()
        self.assertEqual(feed.snapshot, '')

    def test_xmltv_refresh_builds_retention_history(self):
        from web.xmltv import refresh_feed
        feed = XmltvFeed.objects.create(
            name='retained-xml',
            url='https://example.test/retained.xml',
            user_agent='Custom-EPG-Agent/1.0',
        )
        xml = (
            f'<tv><channel id="one"><display-name>one</display-name>'
            f'<display-name>One Alias</display-name></channel>'
            f'<programme channel="one" start="{self.day:%Y%m%d}100000 +0800" '
            f'stop="{self.day:%Y%m%d}110000 +0800">'
            f'<title>retained show</title></programme></tv>'
        ).encode()

        def download(url, destination, **kwargs):
            self.assertEqual(kwargs['user_agent'], 'Custom-EPG-Agent/1.0')
            Path(destination).write_bytes(xml)
            kwargs['validate']()

        with tempfile.TemporaryDirectory() as folder, override_settings(
            DATA_DIR=folder
        ), patch('web.xmltv.download', side_effect=download):
            result = refresh_feed(feed.pk)
            history = Path(folder) / 'xmltv' / f'{feed.pk}-history.sqlite3'
            self.assertTrue(history.is_file())
            with sqlite3.connect(history) as db:
                count = db.execute(
                    'SELECT COUNT(*) FROM programmes'
                ).fetchone()[0]
                url = db.execute(
                    "SELECT value FROM meta WHERE key='url'"
                ).fetchone()[0]
            self.assertEqual(count, 1)
            self.assertEqual(url, feed.url)
            self.assertEqual(result['status'], 'success')

    def test_xmltv_download_sets_custom_or_default_user_agent(self):
        from web.xmltv import DEFAULT_USER_AGENT, _download
        session = MagicMock()
        session.__enter__.return_value = session
        session.headers = {}
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [b'<tv/>']
        session.get.return_value = response
        with tempfile.TemporaryDirectory() as folder, patch(
            'web.xmltv.requests.Session', return_value=session
        ), patch(
            'web.url_policy.validate_fetch_url',
            side_effect=lambda url, **kwargs: url,
        ):
            destination = Path(folder) / 'feed.xml'
            _download(
                'https://example.test/feed.xml',
                destination,
                user_agent='Custom-EPG-Agent/2.0',
            )
            self.assertEqual(
                session.headers['User-Agent'], 'Custom-EPG-Agent/2.0'
            )
            _download('https://example.test/feed.xml', destination)
            self.assertEqual(
                session.headers['User-Agent'], DEFAULT_USER_AGENT
            )
