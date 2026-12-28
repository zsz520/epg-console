import base64
import datetime
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone

from web.catalog import name_key
from web.logo_management import references
from web.models import ChangeSet, Channel, Epg, LogoMapping, Task
from web.runtime_config import get_config


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class LogoMappingTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='logo-mapping-'))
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
        self.admin = get_user_model().objects.create_superuser(
            'mapping-admin', password='test'
        )

    def make_channel(self, name, *, enabled=True):
        return Channel.objects.create(
            name=name,
            tvg_name=name,
            tvg_id=name,
            sort='测试',
            source='cctv',
            channel_id=f'<cctv:{name}>',
            ineed=1 if enabled else 0,
            has_epg=1 if enabled else 0,
        )

    def add_programme(self, channel, title):
        start = timezone.make_aware(
            datetime.datetime.combine(self.day, datetime.time(9))
        )
        Epg.objects.create(
            channel_id=str(channel.pk),
            program_date=self.day,
            starttime=start,
            endtime=start + datetime.timedelta(hours=1),
            title=title,
            descr='',
            source='cctv',
        )

    def test_explicit_mapping_wins_for_independent_diyp_logo(self):
        regular = self.make_channel('北京卫视')
        self.add_programme(regular, '北京卫视新闻')
        fourk = self.make_channel('北京卫视4K', enabled=False)
        fourk.logo = '/logo/channel-4k.png'
        fourk.save()
        LogoMapping.objects.create(
            channel_name='北京卫视4K',
            logo_url='https://logo.test/mapped-4k.png',
        )

        response = self.client.get('/epg/', {'ch': '北京卫视4K'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['channel_name'], '北京卫视')
        self.assertIn('北京卫视新闻', [row['title'] for row in payload['epg_data']])
        self.assertEqual(payload['icon'], 'https://logo.test/mapped-4k.png')

    def test_fuzzy_epg_prefers_shortest_prefix(self):
        short = self.make_channel('CCTV1')
        long = self.make_channel('CCTV1综合')
        self.add_programme(short, '短名节目')
        self.add_programme(long, '长名节目')

        response = self.client.get('/epg/', {'ch': 'CCTV'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['channel_name'], 'CCTV1')
        self.assertIn('短名节目', [row['title'] for row in response.json()['epg_data']])

    def test_fuzzy_epg_prefers_longest_name_contained_in_query(self):
        short = self.make_channel('卫视')
        long = self.make_channel('北京卫视')
        self.add_programme(short, '短名节目')
        self.add_programme(long, '长名节目')

        response = self.client.get('/epg/', {'ch': '中央北京卫视'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['channel_name'], '北京卫视')
        self.assertIn('长名节目', [row['title'] for row in response.json()['epg_data']])

    def test_fuzzy_logo_mapping_and_disable_switch(self):
        regular = self.make_channel('北京卫视')
        self.add_programme(regular, '北京卫视新闻')
        LogoMapping.objects.create(
            channel_name='北京卫视',
            logo_url='https://logo.test/regular.png',
        )
        LogoMapping.objects.create(
            channel_name='北京卫视4K高清',
            logo_url='https://logo.test/4k-hd.png',
        )

        response = self.client.get('/epg/', {'ch': '北京卫视4K'})
        self.assertEqual(response.json()['icon'], 'https://logo.test/4k-hd.png')

        config = get_config()
        config.options['diyp_fuzzy_enabled'] = False
        config.save()
        response = self.client.get('/epg/', {'ch': '中央北京卫视'})
        self.assertEqual(response.json()['channel_name'], '中央北京卫视')
        self.assertEqual(response.json()['epg_data'], [])

    def test_fuzzy_mapping_does_not_cross_4k_or_numeric_suffixes(self):
        base = self.make_channel('北京卫视')
        base.logo = '/logo/beijing-base.png'
        base.save()
        self.add_programme(base, '北京卫视新闻')
        LogoMapping.objects.create(
            channel_name='北京卫视4K',
            logo_url='https://logo.test/beijing-4k.png',
        )
        response = self.client.get('/epg/', {'ch': '北京卫视高清'})
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/beijing-base.png',
        )

        cctv1 = self.make_channel('CCTV1')
        cctv1.logo = '/logo/cctv1.png'
        cctv1.save()
        self.add_programme(cctv1, 'CCTV1 新闻')
        LogoMapping.objects.create(
            channel_name='CCTV16',
            logo_url='https://logo.test/cctv16.png',
        )
        response = self.client.get('/epg/', {'ch': 'CCTV1高清'})
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/cctv1.png',
        )

    def test_logo_mapping_crud_requires_change_permission(self):
        self.client.force_login(self.admin)
        response = self.client.post('/admin/logos/', {
            'action': 'mapping_add',
            'channel_name': '北京卫视4K',
            'logo_url': 'https://logo.test/4k.png',
        })
        self.assertEqual(response.status_code, 302)
        mapping = LogoMapping.objects.get()
        self.assertEqual(mapping.normalized_name, name_key('北京卫视4K'))

        self.client.post('/admin/logos/', {
            'action': 'mapping_update',
            'mapping_id': mapping.pk,
            'channel_name': '北京卫视 4K',
            'logo_url': 'https://logo.test/updated.png',
        })
        mapping.refresh_from_db()
        self.assertEqual(mapping.channel_name, '北京卫视 4K')
        self.assertEqual(mapping.logo_url, 'https://logo.test/updated.png')
        page = self.client.get('/admin/logos/')
        self.assertContains(page, '频道名 → 台标映射')
        self.assertContains(page, '北京卫视 4K')
        self.assertContains(page, 'logo-mapping-search')
        self.assertContains(page, '仅单独映射')
        self.assertContains(page, 'data-search=')

        mapping_delete = self.client.post('/admin/logos/?q=CCTV&kind=mapping&per_page=25&page=1', {
            'action': 'mapping_delete',
            'mapping_id': mapping.pk,
        })
        self.assertFalse(LogoMapping.objects.exists())
        location = urlsplit(mapping_delete['Location'])
        self.assertEqual(mapping_delete.status_code, 302)
        self.assertEqual(location.path, '/admin/logos/')
        self.assertEqual(location.fragment, 'logo-mappings')
        self.assertEqual(parse_qs(location.query), {
            'q': ['CCTV'], 'kind': ['mapping'], 'per_page': ['25'], 'page': ['1'],
        })

        viewer = get_user_model().objects.create_user(
            'mapping-viewer', is_staff=True, password='test'
        )
        viewer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='web', codename='view_channel'
        ))
        self.client.force_login(viewer)
        self.assertEqual(self.client.get('/admin/logos/').status_code, 200)
        self.assertEqual(self.client.post('/admin/logos/', {
            'action': 'mapping_add',
            'channel_name': 'CCTV1',
            'logo_url': 'https://logo.test/1.png',
        }).status_code, 403)

    def test_local_logo_mapping_validates_file_and_protects_cleanup(self):
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        (logo_dir / 'beijing-4k.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        self.client.force_login(self.admin)

        self.client.post('/admin/logos/', {
            'action': 'mapping_add',
            'channel_name': '北京卫视4K',
            'logo_url': '/logo/beijing-4k.png',
        })
        mapping = LogoMapping.objects.get()
        self.assertIn('台标映射：北京卫视4K', references()['beijing-4k.png'])

        response = self.client.post('/admin/logos/', {
            'action': 'mapping_update',
            'mapping_id': mapping.pk,
            'channel_name': '北京卫视4K',
            'logo_url': '/logo/missing.png',
        })
        self.assertEqual(response.status_code, 302)
        mapping.refresh_from_db()
        self.assertEqual(mapping.logo_url, '/logo/beijing-4k.png')

    def test_xml_logo_references_use_channel_icons_and_invalidate_on_change(self):
        with tempfile.TemporaryDirectory() as folder:
            xml = Path(folder) / 'all.xml'
            xml.write_text(
                '<tv generator-info-name="EPG Console">'
                '<channel id="one"><display-name>频道一</display-name>'
                '<icon src="http://example.test/logo/one.png"/></channel>'
                '<programme channel="one" start="20261227100000 +0800">'
                '<title>节目</title></programme></tv>',
                encoding='utf-8',
            )
            with patch('utils.general.root_dir', folder):
                self.assertIn('XML：all.xml', references()['one.png'])

                xml.write_text(
                    '<tv generator-info-name="EPG Console">'
                    '<channel id="one"><display-name>频道一</display-name>'
                    '<icon src="http://example.test/logo/two.png"/></channel>'
                    '<programme channel="one" start="20261227100000 +0800">'
                    '<title>节目</title></programme></tv>',
                    encoding='utf-8',
                )
                changed = references()
                self.assertNotIn('one.png', changed)
                self.assertIn('XML：all.xml', changed['two.png'])

    def test_old_settings_form_preserves_new_diyp_and_xmltv_switches(self):
        config = get_config()
        config.options['diyp_fuzzy_enabled'] = False
        config.options['diyp_xmltv_fallback'] = False
        config.options['diyp_default_logo_enabled'] = True
        config.options['xmltv_retain_days'] = 14
        config.save()
        from web.settings_form import SettingsForm
        form = SettingsForm({
            'task_timeout_seconds': 3600,
            'source_timeout_seconds': 120,
        }, instance=config)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.cleaned_data['diyp_fuzzy_enabled'])
        self.assertFalse(form.cleaned_data['diyp_xmltv_fallback'])
        self.assertTrue(form.cleaned_data['diyp_default_logo_enabled'])
        self.assertEqual(form.cleaned_data['xmltv_retain_days'], 14)

    def test_bulk_logo_transfer_includes_mappings_without_file_conflict(self):
        from web.logos import run

        png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            '+A8AAQUBAScY42YAAAAASUVORK5CYII='
        )
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        (logo_dir / 'source.png').write_bytes(png)
        mapping = LogoMapping.objects.create(
            channel_name='北京卫视4K',
            logo_url='/logo/source.png',
        )
        conflict = self.make_channel('北京卫视4K')
        conflict.logo = '/logo/source.png'
        conflict.save(update_fields=['logo'])
        channel = self.make_channel('转存测试频道')
        channel.logo = '/logo/source.png'
        channel.save(update_fields=['logo'])
        task = Task.objects.create(
            kind='logo',
            status='running',
            requested_by=self.admin,
            params={
                'channel_ids': [channel.pk],
                'mapping_ids': [mapping.pk],
                'base': 'http://example.test',
            },
        )
        with patch('web.tasks.enqueue'):
            run(task)

        channel.refresh_from_db()
        conflict.refresh_from_db()
        mapping.refresh_from_db()
        task.refresh_from_db()
        self.assertTrue(channel.logo.startswith('http://example.test/logo/'))
        self.assertEqual(conflict.logo, '/logo/source.png')
        self.assertTrue(
            mapping.logo_url.startswith(
                'http://example.test/logo/北京卫视4K'
            )
        )
        self.assertNotEqual(
            mapping.logo_url,
            'http://example.test/logo/北京卫视4K.png',
        )
        self.assertEqual(task.status, 'success')
        self.assertIn('映射 1', task.summary)

    def test_bulk_transfer_page_queues_mapping_ids(self):
        mapping = LogoMapping.objects.create(
            channel_name='北京卫视4K',
            logo_url='https://logo.test/4k.png',
        )
        self.client.force_login(self.admin)
        page = self.client.get('/admin/channels/logos/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '同名频道时自动追加后缀')
        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='logo', status='queued')
            enqueue.return_value = (task, True)
            response = self.client.post('/admin/channels/logos/')
        self.assertEqual(response.status_code, 302)
        params = enqueue.call_args.kwargs['params']
        self.assertIn(mapping.pk, params['mapping_ids'])

    def test_logo_center_lists_channels_and_updates_channel_logo(self):
        channel = self.make_channel('台标测试频道')
        configured = self.make_channel('已有台标频道')
        configured.logo = 'https://logo.test/old.png'
        configured.save(update_fields=['logo'])
        self.client.force_login(self.admin)

        page = self.client.get('/admin/logos/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'DIYP 默认台标')
        self.assertContains(page, '台标测试频道')
        self.assertContains(page, '已有台标频道')
        self.assertContains(page, 'data-configured="0"')
        self.assertContains(page, 'data-configured="1"')
        self.assertContains(page, 'logo-url-upload')
        self.assertContains(page, 'logo-url-store')
        self.assertContains(page, 'logo-mapping-search')

        with self.captureOnCommitCallbacks(execute=True), \
                patch('web.tasks.enqueue') as enqueue:
            response = self.client.post('/admin/logos/', {
                'action': 'channel_logo_update',
                'channel_id': channel.pk,
                'logo_url': 'https://logo.test/new.png',
            })
        self.assertEqual(response.status_code, 302)
        channel.refresh_from_db()
        self.assertEqual(channel.logo, 'https://logo.test/new.png')
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.args[0], 'xml')
        self.assertTrue(ChangeSet.objects.filter(title='/admin/logos/').exists())

        self.client.post('/admin/logos/', {
            'action': 'channel_logo_update',
            'channel_id': channel.pk,
            'logo_url': '',
        })
        channel.refresh_from_db()
        self.assertEqual(channel.logo, '')

    def test_logo_page_merges_local_files_without_duplicate_panel(self):
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        (logo_dir / 'channel-a.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        (logo_dir / 'unused.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        channel = self.make_channel('本地文件频道')
        channel.logo = '/logo/channel-a.png'
        channel.save(update_fields=['logo'])
        self.client.force_login(self.admin)

        page = self.client.get('/admin/logos/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '<h1>台标管理</h1>')
        self.assertNotContains(page, 'LOGO 管理')
        self.assertNotContains(page, 'id="logo-files"')
        self.assertNotContains(page, '<h2>本地台标文件</h2>')
        self.assertContains(page, '频道台标与本地文件')
        self.assertContains(page, 'channel-a.png')
        self.assertContains(page, 'unused.png')
        self.assertContains(page, 'form="logo-files-form"')
        self.assertContains(page, 'logo-select-all')
        self.assertContains(page, '未引用')
        self.assertContains(page, '下载选中')

        filtered = self.client.get('/admin/logos/?q=unused.png')
        self.assertContains(filtered, 'unused.png')
        self.assertNotContains(filtered, '本地文件频道')

        dashboard = self.client.get('/admin/')
        self.assertContains(dashboard, '台标管理')
        self.assertContains(dashboard, '/admin/logos/')
        self.assertNotContains(dashboard, 'LOGO 管理')

    def test_logo_page_filters_group_and_mapping_only(self):
        cctv = self.make_channel('央视频道')
        cctv.sort = '央视'
        cctv.save(update_fields=['sort'])
        satellite = self.make_channel('卫视频道')
        satellite.sort = '卫视'
        satellite.save(update_fields=['sort'])
        LogoMapping.objects.create(
            channel_name='央视频道',
            logo_url='https://logo.test/cctv.png',
        )
        LogoMapping.objects.create(
            channel_name='卫视频道',
            logo_url='https://logo.test/satellite.png',
        )
        LogoMapping.objects.create(
            channel_name='自定义映射',
            logo_url='https://logo.test/custom.png',
        )
        self.client.force_login(self.admin)

        response = self.client.get(
            '/admin/logos/?kind=mapping&group=央视'
        )
        self.assertContains(response, '覆盖频道“央视频道”')
        self.assertNotContains(response, '覆盖频道“卫视频道”')
        self.assertNotContains(response, '自定义映射')
        self.assertNotContains(response, 'logo-channel-row')

        all_mappings = self.client.get('/admin/logos/?kind=mapping')
        self.assertContains(all_mappings, '自定义映射')
        self.assertContains(all_mappings, '覆盖频道“卫视频道”')

        grouped = self.client.get('/admin/logos/?group=央视')
        self.assertContains(grouped, '央视频道')
        self.assertNotContains(grouped, '卫视频道')

    def test_logo_page_paginates_fifty_entries(self):
        for index in range(55):
            self.make_channel(f'分页频道{index + 1:02d}')
        self.client.force_login(self.admin)

        first = self.client.get('/admin/logos/')
        self.assertEqual(first.status_code, 200)
        self.assertContains(first, '分页频道01')
        self.assertNotContains(first, '分页频道55')
        self.assertContains(first, '第 1 / 2 页')
        self.assertContains(first, '共 55 条 · 第 1 / 2 页')
        self.assertContains(first, 'data-page-size-select')
        self.assertContains(first, '25 条')
        self.assertContains(first, '500 条')
        self.assertNotContains(first, '15 条')

        second = self.client.get('/admin/logos/?page=2')
        self.assertContains(second, '分页频道55')
        self.assertNotContains(second, '分页频道01')
        self.assertContains(second, '第 2 / 2 页')

        compact = self.client.get('/admin/logos/?per_page=25&page=2')
        self.assertContains(compact, '分页频道26')
        self.assertNotContains(compact, '分页频道01')
        self.assertContains(compact, '第 2 / 3 页')

        invalid = self.client.get('/admin/logos/?per_page=15')
        self.assertContains(invalid, 'selected>50 条')
        self.assertNotContains(invalid, 'selected>15 条')

    def test_merged_logo_page_bulk_delete_keeps_referenced_files(self):
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        used = logo_dir / 'used.png'
        unused = logo_dir / 'unused.png'
        used.write_bytes(b'\x89PNG\r\n\x1a\n')
        unused.write_bytes(b'\x89PNG\r\n\x1a\n')
        os.utime(used, (315532800, 315532800))
        os.utime(unused, (315532800, 315532800))
        channel = self.make_channel('保留台标频道')
        channel.logo = '/logo/used.png'
        channel.save(update_fields=['logo'])
        self.client.force_login(self.admin)

        filtered_url = (
            '/admin/logos/?q=unused&filter=unused&kind=file'
            '&per_page=25&page=1'
        )
        page = self.client.get(filtered_url)
        response = self.client.post(filtered_url, {
            'action': 'delete_selected',
            'plan': page.context['plan'],
            'selected': ['unused.png', 'used.png'],
        })
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response['Location'])
        self.assertEqual(location.path, '/admin/logos/')
        self.assertEqual(location.fragment, '')
        self.assertEqual(parse_qs(location.query), {
            'q': ['unused'],
            'filter': ['unused'],
            'kind': ['file'],
            'per_page': ['25'],
            'page': ['1'],
        })
        self.assertFalse(unused.exists())
        self.assertTrue(used.exists())

        page = self.client.get('/admin/logos/')
        download = self.client.post('/admin/logos/', {
            'action': 'download',
            'plan': page.context['plan'],
            'selected': ['used.png'],
        })
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download['Content-Type'], 'application/zip')
        self.assertTrue(download.getvalue().startswith(b'PK'))

    def test_channel_logo_rejects_missing_local_file(self):
        channel = self.make_channel('本地台标频道')
        channel.logo = 'https://logo.test/keep.png'
        channel.save(update_fields=['logo'])
        self.client.force_login(self.admin)

        response = self.client.post('/admin/logos/', {
            'action': 'channel_logo_update',
            'channel_id': channel.pk,
            'logo_url': '/logo/missing.png',
        })
        self.assertEqual(response.status_code, 302)
        channel.refresh_from_db()
        self.assertEqual(channel.logo, 'https://logo.test/keep.png')

    def test_default_logo_updates_config_and_protects_local_file(self):
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        (logo_dir / 'default.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        self.client.force_login(self.admin)

        response = self.client.post('/admin/logos/', {
            'action': 'default_logo_update',
            'logo_url': '/logo/default.png',
        })
        self.assertEqual(response.status_code, 302)
        config = get_config()
        config.refresh_from_db()
        self.assertEqual(config.options['diyp_default_logo'], '/logo/default.png')
        self.assertIn('DIYP 默认台标', references()['default.png'])
        page = self.client.get('/admin/logos/')
        self.assertContains(page, '/logo/default.png')

        self.client.post('/admin/logos/', {
            'action': 'default_logo_update',
            'logo_url': '',
        })
        config.refresh_from_db()
        self.assertEqual(config.options['diyp_default_logo'], '')

    def test_diyp_uses_default_logo_only_when_nothing_matches(self):
        config = get_config()
        config.options['diyp_default_logo'] = 'https://logo.test/default.png'
        config.options['diyp_default_logo_enabled'] = False
        config.save()

        response = self.client.get('/epg/', {'ch': '完全未匹配频道'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['icon'], '')

        config.options['diyp_default_logo_enabled'] = True
        config.save()
        response = self.client.get('/epg/', {'ch': '完全未匹配频道'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['icon'], 'https://logo.test/default.png')

        channel = self.make_channel('已有频道')
        channel.logo = '/logo/channel.png'
        channel.save(update_fields=['logo'])
        self.add_programme(channel, '已有节目')
        response = self.client.get('/epg/', {'ch': '已有频道'})
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/channel.png',
        )

    def test_bulk_logo_transfer_includes_default_logo(self):
        from web.logos import run

        png = base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
            '+A8AAQUBAScY42YAAAAASUVORK5CYII='
        )
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        (logo_dir / 'source.png').write_bytes(png)
        config = get_config()
        config.options['diyp_default_logo'] = '/logo/source.png'
        config.save()
        task = Task.objects.create(
            kind='logo',
            status='running',
            requested_by=self.admin,
            params={
                'channel_ids': [],
                'mapping_ids': [],
                'default_logo': '/logo/source.png',
                'base': 'http://example.test',
            },
        )
        with patch('web.tasks.enqueue'):
            run(task)

        config.refresh_from_db()
        task.refresh_from_db()
        self.assertTrue(
            config.options['diyp_default_logo'].startswith(
                'http://example.test/logo/默认台标'
            )
        )
        self.assertEqual(task.status, 'success')
        self.assertIn('默认台标 1', task.summary)

    def test_bulk_transfer_page_queues_default_logo(self):
        config = get_config()
        config.options['diyp_default_logo'] = 'https://logo.test/default.png'
        config.save()
        self.client.force_login(self.admin)
        page = self.client.get('/admin/channels/logos/')
        self.assertContains(page, 'DIYP 默认台标')
        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='logo', status='queued')
            enqueue.return_value = (task, True)
            self.client.post('/admin/channels/logos/')
        params = enqueue.call_args.kwargs['params']
        self.assertEqual(params['default_logo'], 'https://logo.test/default.png')

    def test_viewer_cannot_update_channel_or_default_logo(self):
        viewer = get_user_model().objects.create_user(
            'logo-viewer', is_staff=True, password='test'
        )
        viewer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='web', codename='view_channel'
        ))
        self.client.force_login(viewer)
        channel = self.make_channel('只读频道')
        self.assertEqual(self.client.post('/admin/logos/', {
            'action': 'channel_logo_update',
            'channel_id': channel.pk,
            'logo_url': 'https://logo.test/no.png',
        }).status_code, 403)
        self.assertEqual(self.client.post('/admin/logos/', {
            'action': 'default_logo_update',
            'logo_url': 'https://logo.test/no.png',
        }).status_code, 403)

    def test_local_logo_urls_keep_chinese_names_and_decode_existing_links(self):
        from web.logos import address, readable_url

        self.assertEqual(
            address('http://example.test', '北京卫视4K.png'),
            'http://example.test/logo/北京卫视4K.png',
        )
        self.assertEqual(
            readable_url(
                'http://example.test/logo/'
                '%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%864K.png?v=abc'
            ),
            'http://example.test/logo/北京卫视4K.png',
        )
        logo_dir = self.data / 'logo'
        logo_dir.mkdir()
        (logo_dir / '北京卫视4K.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        self.assertEqual(
            self.client.get('/logo/北京卫视4K.png').status_code, 200
        )
        self.assertEqual(
            self.client.get(
                '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%864K.png'
            ).status_code,
            200,
        )

    def test_migration_strips_local_logo_version_queries(self):
        import importlib
        from django.apps import apps

        logo_dir = self.data / 'logo'
        logo_dir.mkdir(exist_ok=True)
        (logo_dir / 'local.png').write_bytes(b'\x89PNG\r\n\x1a\n')
        channel = self.make_channel('迁移测试频道')
        channel.logo = 'http://example.test/logo/local.png?v=111111111111'
        channel.save(update_fields=['logo'])
        mapping = LogoMapping.objects.create(
            channel_name='迁移映射',
            logo_url='/logo/local.png?v=222222222222',
        )
        config = get_config()
        config.options['diyp_default_logo'] = '/logo/local.png?v=333333333333'
        config.save()

        migration = importlib.import_module(
            'web.migrations.0041_strip_local_logo_version'
        )
        migration.strip_local_logo_versions(apps, None)

        channel.refresh_from_db()
        mapping.refresh_from_db()
        config.refresh_from_db()
        self.assertEqual(channel.logo, 'http://example.test/logo/local.png')
        self.assertEqual(mapping.logo_url, '/logo/local.png')
        self.assertEqual(
            config.options['diyp_default_logo'],
            '/logo/local.png',
        )

    def test_diyp_and_logo_page_display_decoded_chinese_logo_urls(self):
        channel = self.make_channel('北京卫视')
        channel.logo = (
            '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%86.png?v=abc'
        )
        channel.save(update_fields=['logo'])
        self.add_programme(channel, '北京卫视新闻')
        LogoMapping.objects.create(
            channel_name='北京卫视4K',
            logo_url=(
                '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%864K.png?v=abc'
            ),
        )

        response = self.client.get('/epg/', {'ch': '北京卫视'})
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/北京卫视.png',
        )

        self.client.force_login(self.admin)
        page = self.client.get('/admin/logos/')
        self.assertContains(page, '/logo/北京卫视.png')
        self.assertContains(page, '/logo/北京卫视4K.png')
        self.assertNotContains(page, '?v=abc')
        self.assertNotContains(page, '%E5%8C%97%E4%BA%AC')

    def test_channel_edit_form_shows_readable_chinese_logo_address(self):
        channel = self.make_channel('北京卫视')
        channel.logo = '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%86.png?v=abc'
        channel.save(update_fields=['logo'])
        self.client.force_login(self.admin)

        page = self.client.get(f'/admin/web/channel/{channel.pk}/change/')
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            page.context['adminform'].form['logo'].value(),
            '/logo/北京卫视.png',
        )
        self.assertNotContains(page, '%E5%8C%97%E4%BA%AC')
        self.assertNotContains(page, '?v=abc')

        from web.forms import ChannelForm
        form = ChannelForm(
            data={'logo': '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%86.png?v=abc'},
            instance=channel,
        )
        self.assertEqual(
            form['logo'].value(),
            '/logo/北京卫视.png',
        )
