import base64
import datetime
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone

from web.catalog import name_key
from web.logo_management import references
from web.models import Channel, Epg, LogoMapping, Task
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

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})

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

        response = self.client.get('/api/diyp/', {'ch': 'CCTV'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['channel_name'], 'CCTV1')
        self.assertIn('短名节目', [row['title'] for row in response.json()['epg_data']])

    def test_fuzzy_epg_prefers_longest_name_contained_in_query(self):
        short = self.make_channel('卫视')
        long = self.make_channel('北京卫视')
        self.add_programme(short, '短名节目')
        self.add_programme(long, '长名节目')

        response = self.client.get('/api/diyp/', {'ch': '中央北京卫视'})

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

        response = self.client.get('/api/diyp/', {'ch': '北京卫视4K'})
        self.assertEqual(response.json()['icon'], 'https://logo.test/4k-hd.png')

        config = get_config()
        config.options['diyp_fuzzy_enabled'] = False
        config.save()
        response = self.client.get('/api/diyp/', {'ch': '中央北京卫视'})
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
        response = self.client.get('/api/diyp/', {'ch': '北京卫视高清'})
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
        response = self.client.get('/api/diyp/', {'ch': 'CCTV1高清'})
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
        self.assertContains(page, '全部显示')
        self.assertContains(page, 'data-search=')

        self.client.post('/admin/logos/', {
            'action': 'mapping_delete',
            'mapping_id': mapping.pk,
        })
        self.assertFalse(LogoMapping.objects.exists())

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

    def test_old_settings_form_preserves_new_diyp_and_xmltv_switches(self):
        config = get_config()
        config.options['diyp_fuzzy_enabled'] = False
        config.options['diyp_xmltv_fallback'] = False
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
                'http://example.test/logo/' + quote('北京卫视4K')
            )
        )
        self.assertNotEqual(
            mapping.logo_url,
            'http://example.test/logo/' + quote('北京卫视4K') + '.png',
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
