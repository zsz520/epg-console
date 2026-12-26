import base64
import json
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from django.test import Client, TestCase, override_settings

from web.api_access import create_secret
from web.models import ApiAccessKey, Channel, ChangeSet
from web.runtime_config import get_config


PNG_BASE64 = (
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB'
    'AScY42YAAAAASUVORK5CYII='
)


class ManagementApiTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='epg-management-api-test-'))
        self.addCleanup(lambda: shutil.rmtree(self.data, ignore_errors=True))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        config = get_config()
        config.options = {**(config.options or {}), 'debug_api_enabled': True}
        config.save()
        self.channel = Channel.objects.create(
            name='管理 API 测试频道', tvg_name='manage-api-test',
            tvg_id='manage-api-test', sort='测试', source='cctv',
            channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        )
        self.write_key = ApiAccessKey.objects.create(
            name='manage-write', allow_diyp=False, allow_web=False,
            allow_debug=False, allow_write=True,
        )
        self.write_secret = create_secret(self.write_key)
        self.write_key.save()
        self.debug_key = ApiAccessKey.objects.create(
            name='debug-only', allow_diyp=False, allow_web=False,
            allow_debug=True, allow_write=False,
        )
        self.debug_secret = create_secret(self.debug_key)
        self.debug_key.save()
        self.client = Client()
        self.headers = {'HTTP_X_API_KEY': self.write_secret}

    def post_json(self, path, payload, **headers):
        return self.client.post(
            path, data=json.dumps(payload), content_type='application/json',
            **(headers or self.headers),
        )

    def test_write_permission_is_separate_and_header_only(self):
        url = '/api/ai/manage/settings/'
        body = {'export_include_logos': True}
        self.assertEqual(self.client.post(url, data='{}', content_type='application/json',
                                          HTTP_X_API_KEY=self.debug_secret).status_code, 401)
        self.assertEqual(self.client.post(url, data='{}', content_type='application/json',
                                          HTTP_X_API_KEY=self.write_secret).status_code, 400)
        self.assertEqual(self.client.get('/api/ai/status/',
                                         HTTP_X_API_KEY=self.write_secret).status_code, 401)
        with patch('web.tasks.enqueue'):
            response = self.post_json(url, body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post_json(url, body).status_code, 200)
        self.assertEqual(Client().post(url, data='{}', content_type='application/json').status_code, 401)

    def test_batch_logo_base64_updates_channel_and_records_history(self):
        payload = {
            'items': [{
                'channel_id': self.channel.pk,
                'logo_base64': 'data:image/png;base64,' + PNG_BASE64,
            }],
        }
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post_json('/api/ai/manage/logos/', payload)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body['updated'], 1)
        self.assertEqual(body['failed'], 0)
        self.channel.refresh_from_db()
        self.assertTrue(self.channel.logo.startswith('http://testserver/logo/'))
        self.assertTrue(urlsplit(self.channel.logo).path.endswith('.png'))
        self.assertTrue((self.data / 'logo').exists())
        history = ChangeSet.objects.filter(title__contains='管理 API 批量更新台标').first()
        self.assertIsNotNone(history)
        self.assertTrue(any(
            'logo' in {**entry.get('before', {}), **entry.get('after', {})}
            for entry in history.entries
        ))

    def test_batch_logo_url_is_stored_and_not_echoed(self):
        stored = 'http://testserver/logo/mock.png'
        with patch('web.logos.store', return_value=(stored, True)) as store:
            response = self.post_json('/api/ai/manage/logos/', {'items': [{
                'channel_id': self.channel.pk,
                'logo_url': 'https://example.com/public-logo.png',
            }]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['updated'], 1)
        self.assertNotIn(b'https://example.com/public-logo.png', response.content)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.logo, stored)
        store.assert_called_once_with(
            'https://example.com/public-logo.png',
            'http://testserver', self.channel.name, self.channel.pk,
        )

    def test_batch_logo_rejects_invalid_items_without_echoing_payload(self):
        original = self.channel.logo
        response = self.post_json('/api/ai/manage/logos/', {'items': [{
            'channel_id': self.channel.pk,
            'logo_base64': 'not-valid-base64-SECRET',
        }]})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['failed'], 1)
        self.assertNotIn(b'SECRET', response.content)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.logo, original)

    def test_settings_endpoint_changes_only_whitelisted_export_options(self):
        config = get_config()
        with patch('web.tasks.enqueue') as enqueue, self.captureOnCommitCallbacks(execute=True):
            response = self.post_json('/api/ai/manage/settings/', {
                'export_include_logos': True,
                'export_include_descriptions': False,
                'export_generator_info_url': 'https://epg.example.test/project',
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(enqueue.called)
        config.refresh_from_db()
        self.assertTrue(config.options['export_include_logos'])
        self.assertFalse(config.options['export_include_descriptions'])
        self.assertEqual(
            config.options['export_generator_info_url'],
            'https://epg.example.test/project',
        )
        for payload in (
            {'git_push_token': 'secret'},
            {'export_generator_info_url': 'ftp://example.test/logo'},
            {'export_include_logos': 'true'},
        ):
            response = self.post_json('/api/ai/manage/settings/', payload)
            self.assertEqual(response.status_code, 400, payload)

    def test_allow_write_defaults_to_false(self):
        self.assertFalse(ApiAccessKey._meta.get_field('allow_write').default)
