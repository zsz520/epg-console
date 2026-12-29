import datetime
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from web.models import Channel, Epg
from web.options import options
from web.runtime_config import get_config
from utils.general import noepg


class XmlOutputTests(TestCase):
    def test_export_lock_serializes_snapshot_writers(self):
        from web.xml_output import export_lock

        entered = threading.Event()
        release = threading.Event()
        second = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            def first():
                with export_lock(directory):
                    entered.set()
                    release.wait(3)

            def waiting():
                entered.wait(3)
                with export_lock(directory):
                    second.set()

            writer = threading.Thread(target=first)
            reader = threading.Thread(target=waiting)
            writer.start()
            try:
                self.assertTrue(entered.wait(1))
                reader.start()
                self.assertFalse(second.wait(0.1))
                release.set()
                writer.join(2)
                reader.join(2)
                self.assertTrue(second.is_set())
                self.assertFalse(writer.is_alive() or reader.is_alive())
            finally:
                release.set()
                writer.join(2)
                if reader.ident is not None:
                    reader.join(2)

    def test_export_switches_default_to_no_logos_and_yes_descriptions(self):
        opts = options()
        self.assertFalse(opts['export_include_logos'])
        self.assertTrue(opts['export_include_descriptions'])
        self.assertEqual(opts['export_generator_info_url'], '')

    def test_epg_lookup_normalizes_channel_querysets_to_string_ids(self):
        today = timezone.localdate()
        channel = Channel.objects.create(
            name='查询参数测试', tvg_name='query-param-test',
            tvg_id='query-param-test', sort='测试', source='cctv',
            channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        )
        start = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
        Epg.objects.create(
            channel_id=str(channel.pk), program_date=today,
            starttime=start, endtime=start + datetime.timedelta(hours=1),
            title='查询测试节目', source='cctv',
        )
        queryset = Channel.objects.filter(pk=channel.pk).values_list('pk')

        result = Epg.get_epgs(Epg, queryset, today)

        self.assertEqual(result.count(), 1)
        self.assertIn(str(channel.pk), result.query.sql_with_params()[1])
        self.assertNotIn((channel.pk,), result.query.sql_with_params()[1])

    def test_noepg_placeholders_are_contiguous_and_have_no_empty_desc(self):
        day = datetime.date(2026, 12, 26)
        root = ET.fromstring('<tv>' + noepg(day) + '</tv>')
        rows = root.findall('programme')
        self.assertEqual(len(rows), 24)
        self.assertTrue(all(row.find('desc') is None for row in rows))
        for previous, current in zip(rows, rows[1:]):
            self.assertEqual(previous.get('stop'), current.get('start'))
        self.assertEqual(rows[-1].get('stop'), '20261226235959 +0800')

    def test_exported_xml_is_standard_without_empty_desc(self):
        from crawl.crawl import gen_xml
        from web.xmltv import expand

        today = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
        channel = Channel.objects.create(
            name='XMLTV 输出测试', tvg_name='xmltv-output-test',
            tvg_id='xmltv-output-test', sort='测试', source='cctv',
            channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
            logo='https://example.com/logo.png',
        )
        Epg.objects.create(
            channel_id=str(channel.pk), program_date=today,
            starttime=start, endtime=start + datetime.timedelta(hours=1),
            title='无简介节目', descr='', source='cctv',
        )
        Epg.objects.create(
            channel_id=str(channel.pk), program_date=today,
            starttime=start + datetime.timedelta(hours=1),
            endtime=start + datetime.timedelta(hours=2),
            title='有简介节目', descr='节目简介', source='cctv',
        )
        config = get_config()
        config.fill_programme_gaps = False
        config.options = {**(config.options or {}), 'export_include_placeholder': True}
        config.options['export_generator_info_url'] = 'https://epg.example.test/project'
        config.save()

        with tempfile.TemporaryDirectory() as directory, \
                patch.dict('crawl.crawl.dirs', {'share': directory}, clear=False), \
                patch('crawl.crawl.cname', 0):
            _, filename = gen_xml('all')
            text = Path(filename).read_text(encoding='utf-8')
            self.assertTrue(text.startswith(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE tv SYSTEM "xmltv.dtd">\n'
            ))
            root = ET.fromstring(text)
            self.assertEqual(root.tag, 'tv')
            self.assertEqual(root.get('generator-info-name'), 'EPG Console')
            self.assertEqual(
                root.get('generator-info-url'),
                'https://epg.example.test/project',
            )
            descriptions = root.findall('.//desc')
            self.assertTrue(descriptions)
            self.assertTrue(all((item.text or '').strip() for item in descriptions))

            placeholder = [row for row in root.findall('programme')
                           if row.get('channel') == '9999']
            by_day = {}
            for row in placeholder:
                by_day.setdefault(row.get('start')[:8], []).append(row)
            self.assertTrue(by_day)
            for rows in by_day.values():
                for previous, current in zip(rows, rows[1:]):
                    self.assertEqual(previous.get('stop'), current.get('start'))

            source = Path(directory) / 'import-source.xml'
            expanded = Path(directory) / 'expanded.xml'
            source.write_text(text, encoding='utf-8')
            expand(source, expanded)
            self.assertEqual(ET.parse(expanded).getroot().tag, 'tv')

    def test_export_can_disable_descriptions_and_enable_logos_independently(self):
        from crawl.crawl import gen_xml

        today = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
        channel = Channel.objects.create(
            name='开关测试频道', tvg_name='xmltv-switch-test',
            tvg_id='xmltv-switch-test', sort='测试', source='cctv',
            channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
            logo='https://example.com/logo.png',
        )
        Epg.objects.create(
            channel_id=str(channel.pk), program_date=today,
            starttime=start, endtime=start + datetime.timedelta(hours=1),
            title='开关节目', descr='不应导出', source='cctv',
        )
        config = get_config()
        config.fill_programme_gaps = False
        config.options = {
            **(config.options or {}),
            'export_include_logos': True,
            'export_include_descriptions': False,
            'export_generator_info_url': '',
            'export_include_placeholder': False,
        }
        config.save()
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict('crawl.crawl.dirs', {'share': directory}, clear=False), \
                patch('crawl.crawl.cname', 0):
            _, filename = gen_xml('all')
            root = ET.parse(filename).getroot()
            self.assertIsNone(root.get('generator-info-url'))
            self.assertIsNotNone(root.find('.//channel/icon'))
            self.assertEqual(root.findall('.//desc'), [])
            self.assertIsNotNone(root.find('.//programme/title'))

    def test_multi_export_matches_individual_xml_files(self):
        from crawl.crawl import gen_xml, gen_xml_files
        from utils.general import xmlinfo

        today = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
        channels = [
            Channel.objects.create(
                name='央视测试', tvg_name='cctv-test', tvg_id='cctv-test',
                sort='央视', source='cctv', channel_id='<cctv:1>',
                ineed=1, has_epg=1,
                logo='https://example.com/cctv.png',
            ),
            Channel.objects.create(
                name='地方测试', tvg_name='local-test', tvg_id='local-test',
                sort='辽宁', source='cctv', channel_id='<cctv:2>',
                ineed=1, has_epg=1,
            ),
            Channel.objects.create(
                name='海外测试', tvg_name='oversea-test', tvg_id='oversea-test',
                sort='香港', source='cctv', channel_id='<cctv:3>',
                ineed=1, has_epg=1,
            ),
        ]
        for index, channel in enumerate(channels):
            Epg.objects.create(
                channel_id=str(channel.pk), program_date=today,
                starttime=start + datetime.timedelta(hours=index),
                endtime=start + datetime.timedelta(hours=index + 1),
                title=f'节目 & <{index}>', descr=f'简介 {index}', source='cctv',
            )
        config = get_config()
        config.fill_programme_gaps = False
        config.options = {
            **(config.options or {}),
            'export_include_descriptions': True,
            'export_include_logos': True,
            'export_include_placeholder': True,
            'cc_categories': ['央视', '卫视'],
            'local_categories': ['辽宁'],
            'overseas_categories': ['香港', '澳门', '台湾', '海外'],
        }
        config.save()

        with tempfile.TemporaryDirectory() as directory, \
                patch('crawl.crawl.cname', 0):
            single_dir = Path(directory) / 'single'
            multi_dir = Path(directory) / 'multi'
            single_dir.mkdir()
            multi_dir.mkdir()
            with patch.dict('crawl.crawl.dirs', {'share': str(single_dir)}, clear=False):
                for sort in xmlinfo:
                    gen_xml(sort)
            with patch.dict('crawl.crawl.dirs', {'share': str(multi_dir)}, clear=False):
                results = gen_xml_files(xmlinfo)
            self.assertEqual(set(results), set(xmlinfo))
            for sort, item in xmlinfo.items():
                self.assertEqual(
                    (single_dir / item['basename']).read_bytes(),
                    (multi_dir / item['basename']).read_bytes(),
                    sort,
                )

    def test_multi_export_projects_shared_channels_once(self):
        from crawl.crawl import gen_xml_files
        from utils.general import xmlinfo
        from web.programmes import project as real_project

        today = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
        channel = Channel.objects.create(
            name='共享频道', tvg_name='shared-test', tvg_id='shared-test',
            sort='央视', source='cctv', channel_id='<cctv:1>',
            ineed=1, has_epg=1,
        )
        Epg.objects.create(
            channel_id=str(channel.pk), program_date=today,
            starttime=start, endtime=start + datetime.timedelta(hours=1),
            title='共享节目', descr='', source='cctv',
        )
        config = get_config()
        config.fill_programme_gaps = False
        config.save()

        with tempfile.TemporaryDirectory() as directory, \
                patch.dict('crawl.crawl.dirs', {'share': directory}, clear=False), \
                patch('crawl.crawl.cname', 0), \
                patch('web.programmes.project', wraps=real_project) as project_mock:
            gen_xml_files(xmlinfo)
        self.assertEqual(project_mock.call_count, 1)


class XmlExportSettingsTests(TestCase):
    def setUp(self):
        self.config = get_config()

    def form(self, **data):
        from web.settings_form import SettingsForm
        return SettingsForm(data={
            'task_timeout_seconds': self.config.task_timeout_seconds,
            'source_timeout_seconds': self.config.source_timeout_seconds,
            **data,
        }, instance=self.config)

    def test_current_form_can_turn_descriptions_off(self):
        form = self.form(
            _settings_version='8',
            _export_description_version='1',
            export_include_descriptions='',
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.config.refresh_from_db()
        self.assertFalse(self.config.options['export_include_descriptions'])

    def test_old_form_preserves_saved_description_switch(self):
        self.config.options = {
            **(self.config.options or {}),
            'export_include_descriptions': False,
        }
        self.config.save()
        form = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.cleaned_data['export_include_descriptions'])

    def test_generator_info_url_is_optional_and_http_only(self):
        for value in ('', 'https://epg.example.test/project', 'http://127.0.0.1:8000/'):
            form = self.form(
                _export_generator_info_version='1',
                export_generator_info_url=value,
            )
            self.assertTrue(form.is_valid(), (value, form.errors))
        for value in ('ftp://example.com/epg', 'https://user:pass@example.com/', 'https://example.com/#x'):
            form = self.form(
                _export_generator_info_version='1',
                export_generator_info_url=value,
            )
            self.assertFalse(form.is_valid(), value)

    def test_old_form_preserves_saved_generator_info_url(self):
        self.config.options = {
            **(self.config.options or {}),
            'export_generator_info_url': 'https://epg.example.test/project',
        }
        self.config.save()
        form = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['export_generator_info_url'],
            'https://epg.example.test/project',
        )


class CrawlCliOptionsTests(SimpleTestCase):
    def test_single_channel_defaults_to_no_save(self):
        from crawl.crawl import _cli_options

        recrawl, channel, day, save = _cli_options([
            '-n', 'CCTV1', '-d', '20261229',
        ])
        self.assertEqual(recrawl, 0)
        self.assertEqual(channel, 'CCTV1')
        self.assertEqual(day, datetime.date(2026, 12, 29))
        self.assertEqual(save, 0)

    def test_full_crawl_and_explicit_save_flags(self):
        from crawl.crawl import _cli_options

        recrawl, channel, day, save = _cli_options([
            '--recrawl', '--save', '1',
        ])
        self.assertEqual(recrawl, 1)
        self.assertEqual(channel, 0)
        self.assertEqual(day, timezone.localdate())
        self.assertEqual(save, 1)
