import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from web.api_access import create_secret
from web.models import (
    AlertEvent,
    ApiAccessKey,
    CatalogChange,
    ChangeSet,
    Channel,
    CrawlFailure,
    LogoMapping,
    SourceEnvironment,
    Task,
    XmltvFeed,
)
from web.runtime_config import get_config


PNG_BASE64 = (
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB'
    'AScY42YAAAAASUVORK5CYII='
)

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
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
            name='manage-write', allow_diyp=False,
            allow_debug=False, allow_write=True,
        )
        self.write_secret = create_secret(self.write_key)
        self.write_key.save()
        self.debug_key = ApiAccessKey.objects.create(
            name='debug-only', allow_diyp=False,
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
        index = self.client.get('/api/ai/', HTTP_X_API_KEY=self.debug_secret)
        self.assertEqual(index.status_code, 200)
        paths = {
            item['path']
            for item in index.json()['management_endpoints']
        }
        self.assertIn('/api/ai/manage/channels/', paths)
        self.assertIn('/api/ai/manage/channel-aliases/', paths)
        self.assertIn('/api/ai/manage/xmltv/', paths)
        self.assertIn('/api/ai/manage/tasks/', paths)
        self.assertIn('/api/ai/manage/settings/', paths)
        self.assertIn('/api/ai/manage/files/', paths)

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

    def test_settings_endpoint_validates_typed_settings_and_redacts_secrets(self):
        config = get_config()
        with patch('web.tasks.enqueue') as enqueue, self.captureOnCommitCallbacks(execute=True):
            response = self.post_json('/api/ai/manage/settings/', {
                'export_include_logos': True,
                'export_include_descriptions': False,
                'export_generator_info_url': 'https://epg.example.test/project',
                'diyp_default_logo_enabled': True,
                'git_push_token': 'write-only-secret',
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(enqueue.called)
        self.assertNotIn('write-only-secret', response.content.decode())
        self.assertEqual(response.json()['settings']['git_push_token'], '***')
        config.refresh_from_db()
        self.assertTrue(config.options['export_include_logos'])
        self.assertFalse(config.options['export_include_descriptions'])
        self.assertTrue(config.options['diyp_default_logo_enabled'])
        self.assertEqual(config.options['git_push_token'], 'write-only-secret')
        self.assertEqual(
            config.options['export_generator_info_url'],
            'https://epg.example.test/project',
        )
        for payload in (
            {'unknown_setting': True},
            {'export_generator_info_url': 'ftp://example.test/logo'},
            {'export_include_logos': 'true'},
        ):
            response = self.post_json('/api/ai/manage/settings/', payload)
            self.assertEqual(response.status_code, 400, payload)
        response = self.post_json('/api/ai/manage/settings/', {
            'git_push_token': None,
            'diyp_default_logo_enabled': False,
        })
        self.assertEqual(response.status_code, 200, response.content)
        config.refresh_from_db()
        self.assertEqual(config.options['git_push_token'], '')
        self.assertFalse(config.options['diyp_default_logo_enabled'])

    def test_management_history_identifies_ai_actor_instead_of_deleted_account(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post_json('/api/ai/manage/logos/', {'items': [{
                'channel_id': self.channel.pk,
                'logo_base64': 'data:image/png;base64,' + PNG_BASE64,
            }]})
        self.assertEqual(response.status_code, 200)
        history = ChangeSet.objects.filter(title__contains='管理 API').latest('pk')
        self.assertEqual(history.actor, 'AI 管理 API · manage-write')
        admin = get_user_model().objects.create_superuser(
            'history-viewer', password='test'
        )
        page_client = Client()
        page_client.force_login(admin)
        page = page_client.get('/admin/changes/')
        self.assertContains(page, 'AI 管理 API · manage-write')
        self.assertNotContains(page, '账号已删除')

    def test_debug_api_exposes_alias_and_logo_mapping_configuration(self):
        self.channel.logo = (
            '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%86.png?v=1'
        )
        self.channel.patten = r'^管理 API 测试频道$'
        self.channel.save(update_fields=['logo', 'patten'])
        LogoMapping.objects.create(
            channel_name='管理 API 测试频道',
            logo_url=(
                '/logo/%E5%8C%97%E4%BA%AC%E5%8D%AB%E8%A7%864K.png?v=2'
            ),
        )
        config = get_config()
        config.options['diyp_default_logo'] = (
            '/logo/%E9%BB%98%E8%AE%A4%E5%8F%B0%E6%A0%87.png?v=3'
        )
        config.options['diyp_default_logo_enabled'] = True
        config.save()

        response = self.client.get(
            '/api/ai/channels/',
            HTTP_X_API_KEY=self.debug_secret,
        )
        self.assertEqual(response.status_code, 200, response.content)
        row = response.json()['results'][0]
        self.assertEqual(row['patten'], r'^管理 API 测试频道$')
        self.assertEqual(row['logo'], '/logo/北京卫视.png')

        response = self.client.get(
            '/api/ai/logo-mappings/',
            HTTP_X_API_KEY=self.debug_secret,
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload['default_logo'], '/logo/默认台标.png')
        self.assertTrue(payload['default_logo_enabled'])
        self.assertEqual(
            payload['results'][0]['logo_url'],
            '/logo/北京卫视4K.png',
        )
        self.assertEqual(
            payload['results'][0]['matches_channel'],
            '管理 API 测试频道',
        )

    def test_channel_api_create_update_enable_disable_delete(self):
        with patch('web.tasks.enqueue') as enqueue:
            response = self.post_json('/api/ai/manage/channels/', {
                'action': 'create',
                'name': '接口新频道',
                'tvg_name': 'api-new',
                'sort': ['测试', '地方'],
                'mapping': '<cctv:cctv2>',
                'logo_base64': 'data:image/png;base64,' + PNG_BASE64,
                'patten': r'^接口新频道$',
            })
        self.assertEqual(response.status_code, 200, response.content)
        created = Channel.objects.get(name='接口新频道')
        self.assertEqual(created.sort, '测试|地方')
        self.assertEqual(created.channel_id, '<cctv:cctv2>')
        self.assertEqual(
            created.logo, 'http://testserver/logo/接口新频道.png'
        )
        self.assertNotIn('?v=', created.logo)
        self.assertEqual(created.patten, r'^接口新频道$')
        self.assertTrue(enqueue.called)

        response = self.post_json('/api/ai/manage/channels/', {
            'action': 'update',
            'id': created.pk,
            'name': '接口改名频道',
            'enabled': False,
        })
        self.assertEqual(response.status_code, 200, response.content)
        created.refresh_from_db()
        self.assertEqual(created.name, '接口改名频道')
        self.assertEqual(created.ineed, 0)

        response = self.post_json('/api/ai/manage/channels/', {
            'action': 'update',
            'id': created.pk,
            'tvg_id': None,
        })
        self.assertEqual(response.status_code, 200, response.content)
        created.refresh_from_db()
        self.assertEqual(created.tvg_id, 'api-new')

        response = self.post_json('/api/ai/manage/channels/', {
            'action': 'enable',
            'ids': [created.pk],
        })
        self.assertEqual(response.status_code, 200, response.content)
        created.refresh_from_db()
        self.assertEqual((created.ineed, created.has_epg), (1, 1))

        response = self.post_json('/api/ai/manage/channels/', {
            'action': 'disable',
            'ids': [created.pk],
        })
        self.assertEqual(response.status_code, 200, response.content)
        created.refresh_from_db()
        self.assertEqual(created.ineed, 0)

        self.assertEqual(self.post_json('/api/ai/manage/channels/', {
            'action': 'delete',
            'id': created.pk,
        }).status_code, 400)
        response = self.post_json('/api/ai/manage/channels/', {
            'action': 'delete',
            'id': created.pk,
            'confirm': True,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Channel.objects.filter(pk=created.pk).exists())

    def test_channel_api_allows_disabled_channel_without_source_mapping(self):
        with patch('web.tasks.enqueue'):
            response = self.post_json('/api/ai/manage/channels/', {
                'action': 'create',
                'name': '接口停用频道',
                'tvg_name': 'api-disabled',
                'sort': ['测试'],
                'enabled': False,
                'has_epg': False,
                'source': '',
                'mapping': '',
            })
        self.assertEqual(response.status_code, 200, response.content)
        created = Channel.objects.get(name='接口停用频道')
        self.assertEqual(
            (created.ineed, created.has_epg, created.source or '', created.channel_id or ''),
            (0, 0, '', ''),
        )

        response = self.post_json('/api/ai/manage/channels/', {
            'action': 'update',
            'id': self.channel.pk,
            'enabled': False,
            'mapping': '',
            'source': '',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.channel.refresh_from_db()
        self.assertEqual(
            (self.channel.ineed, self.channel.source or '', self.channel.channel_id or ''),
            (0, '', ''),
        )

    def test_channel_alias_api_is_atomic_and_validates_regex(self):
        response = self.post_json('/api/ai/manage/channel-aliases/', {
            'items': [
                {'channel_id': self.channel.pk, 'pattern': r'^管理 API 测试频道$'},
            ],
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.patten, r'^管理 API 测试频道$')

        response = self.post_json('/api/ai/manage/channel-aliases/', {
            'items': [
                {'channel_id': self.channel.pk, 'pattern': 'new-pattern'},
                {'channel_id': 999999, 'pattern': '['},
            ],
        })
        self.assertEqual(response.status_code, 400)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.patten, r'^管理 API 测试频道$')

    def test_logo_mapping_default_transfer_and_cleanup_api(self):
        response = self.post_json('/api/ai/manage/logo-mappings/', {
            'action': 'create',
            'channel_name': '北京卫视4K',
            'logo_base64': 'data:image/png;base64,' + PNG_BASE64,
        })
        self.assertEqual(response.status_code, 200, response.content)
        mapping = LogoMapping.objects.get(channel_name='北京卫视4K')
        self.assertIn('北京卫视4K', mapping.logo_url)

        response = self.post_json('/api/ai/manage/default-logo/', {
            'logo_base64': 'data:image/png;base64,' + PNG_BASE64,
        })
        self.assertEqual(response.status_code, 200, response.content)
        config = get_config()
        config.refresh_from_db()
        self.assertIn('默认台标', config.options['diyp_default_logo'])

        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='logo', status='queued')
            enqueue.return_value = (task, True)
            response = self.post_json('/api/ai/manage/logo-transfer/', {
                'scope': 'all',
            })
        self.assertEqual(response.status_code, 200, response.content)
        params = enqueue.call_args.kwargs['params']
        self.assertIn(self.channel.pk, params['channel_ids'])
        self.assertIn(mapping.pk, params['mapping_ids'])
        self.assertIn('default_logo', params)

        unused = self.data / 'logo' / 'unused.png'
        unused.write_bytes(PNG_BASE64.encode())
        os.utime(unused, (1, 1))
        response = self.post_json('/api/ai/manage/logo-cleanup/', {
            'action': 'preview',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('unused.png', response.json()['unused_files'])
        response = self.post_json('/api/ai/manage/logo-cleanup/', {
            'action': 'delete',
            'confirm': True,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(unused.exists())

    def test_xmltv_api_create_update_refresh_delete(self):
        response = self.post_json('/api/ai/manage/xmltv/', {
            'action': 'create',
            'name': '接口 XMLTV',
            'url': 'https://example.test/epg.xml?token=secret',
            'priority': 5,
            'enabled': True,
            'diyp_fallback_enabled': True,
            'schedule_mode': 'interval',
            'schedule_interval_seconds': 3600,
        })
        self.assertEqual(response.status_code, 200, response.content)
        feed = XmltvFeed.objects.get(name='接口 XMLTV')
        self.assertEqual(feed.priority, 5)
        self.assertEqual(response.json()['feed']['priority'], 5)
        self.assertEqual(feed.schedule_interval_seconds, 3600)
        self.assertNotIn('secret', response.content.decode())

        response = self.post_json('/api/ai/manage/xmltv/', {
            'action': 'update',
            'id': feed.pk,
            'name': '接口 XMLTV 更新',
            'priority': 3,
            'enabled': False,
        })
        self.assertEqual(response.status_code, 200, response.content)
        feed.refresh_from_db()
        self.assertEqual(feed.name, '接口 XMLTV 更新')
        self.assertEqual(feed.priority, 3)
        self.assertFalse(feed.enabled)

        invalid = self.post_json('/api/ai/manage/xmltv/', {
            'action': 'update',
            'id': feed.pk,
            'priority': 10000,
        })
        self.assertEqual(invalid.status_code, 400)

        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='xmltv', status='queued')
            enqueue.return_value = (task, True)
            response = self.post_json('/api/ai/manage/xmltv/', {
                'action': 'refresh',
                'id': feed.pk,
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(enqueue.call_args.kwargs['params']['feed_ids'], [feed.pk])

        self.assertEqual(self.post_json('/api/ai/manage/xmltv/', {
            'action': 'delete', 'id': feed.pk,
        }).status_code, 400)
        response = self.post_json('/api/ai/manage/xmltv/', {
            'action': 'delete', 'id': feed.pk, 'confirm': True,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(XmltvFeed.objects.filter(pk=feed.pk).exists())

    def test_task_api_preview_create_cancel_and_validation(self):
        from django.utils import timezone
        response = self.post_json('/api/ai/manage/tasks/', {
            'action': 'preview',
            'date': timezone.localdate().isoformat(),
            'scope': 'all',
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('channels', response.json())

        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='epg', status='queued')
            enqueue.return_value = (task, True)
            response = self.post_json('/api/ai/manage/tasks/', {
                'action': 'create',
                'kind': 'epg',
                'channel_ids': [self.channel.pk],
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(enqueue.call_args.kwargs['params']['channel_ids'], [self.channel.pk])

        queued = Task.objects.create(kind='epg', status='queued')
        response = self.post_json('/api/ai/manage/tasks/', {
            'action': 'cancel',
            'task_id': queued.pk,
        })
        self.assertEqual(response.status_code, 200, response.content)
        queued.refresh_from_db()
        self.assertEqual(queued.status, 'cancelled')

        response = self.post_json('/api/ai/manage/tasks/', {
            'action': 'create',
            'kind': 'catalog',
            'sources': ['missing-source'],
        })
        self.assertEqual(response.status_code, 400)

    def test_source_environment_api_redacts_secrets_and_queues_crawl(self):
        response = self.post_json('/api/ai/manage/source-environments/', {
            'source_id': 'cctv',
            'proxies': ['socks5h://user:proxy-secret@127.0.0.1:1080'],
            'extra_env': {'API_TOKEN': 'env-secret'},
            'workers': 2,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn('proxy-secret', response.content.decode())
        self.assertNotIn('env-secret', response.content.decode())
        row = SourceEnvironment.objects.get(source_id='cctv')
        self.assertIn('proxy-secret', row.proxies)
        self.assertEqual(row.extra_env, {'API_TOKEN': 'env-secret'})
        self.assertEqual(row.workers, 2)

        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='catalog', status='queued')
            enqueue.return_value = (task, True)
            response = self.post_json('/api/ai/manage/source-environments/', {
                'source_id': 'cctv',
                'action': 'crawl',
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(enqueue.call_args.args[0], 'catalog')
        self.assertTrue(enqueue.call_args.kwargs['params']['environment_crawl'])

        with patch('subprocess.run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps({
                'results': [{
                    'index': 0,
                    'proxy': 'socks5h://user:***@127.0.0.1:1080',
                    'success': True,
                    'reason': 'HTTP 200',
                }],
            })
            response = self.post_json('/api/ai/manage/source-environments/', {
                'source_id': 'cctv',
                'action': 'test',
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertNotIn('proxy-secret', response.content.decode())
        self.assertTrue(response.json()['results'][0]['success'])

    def test_inspection_maintenance_catalog_change_undo_and_notification_api(self):
        from django.utils import timezone
        from web.change_history import capture
        from web.models import InspectionReport

        report = InspectionReport.objects.create(
            day=timezone.localdate(),
            channel_count=1,
            issues=[{
                'channel_id': self.channel.pk,
                'name': self.channel.name,
                'kind': 'missing',
                'label': '当天无节目',
                'message': '测试',
                'level': 'error',
            }],
            summary={'当天无节目': 1},
        )
        response = self.post_json('/api/ai/manage/inspections/', {'action': 'run'})
        self.assertEqual(response.status_code, 200, response.content)
        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='epg', status='queued')
            enqueue.return_value = (task, True)
            response = self.post_json('/api/ai/manage/inspections/', {
                'action': 'crawl',
                'report_id': report.pk,
                'channel_ids': [self.channel.pk],
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(enqueue.call_args.kwargs['params']['channel_ids'], [self.channel.pk])

        CrawlFailure.objects.create(
            channel=self.channel,
            program_date=timezone.localdate(),
            reason='测试失败',
        )
        with patch('web.tasks.enqueue') as enqueue:
            task = Task.objects.create(kind='retry', status='queued')
            enqueue.return_value = (task, True)
            response = self.post_json('/api/ai/manage/maintenance/', {
                'action': 'retry',
                'all': True,
            })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(enqueue.call_args.args[0], 'retry')

        event = CatalogChange.objects.create(
            source='cctv',
            kind='renamed',
            old_id='old-id',
            new_id='new-id',
            old_name='旧频道',
            new_name='新频道',
        )
        response = self.post_json('/api/ai/manage/catalog-changes/', {
            'action': 'dismiss',
            'ids': [event.pk],
            'dry_run': True,
        })
        self.assertEqual(response.status_code, 200, response.content)
        response = self.post_json('/api/ai/manage/catalog-changes/', {
            'action': 'dismiss',
            'ids': [event.pk],
            'confirm': True,
        })
        self.assertEqual(response.status_code, 200, response.content)
        event.refresh_from_db()
        self.assertEqual(event.status, 'dismissed')

        with self.captureOnCommitCallbacks(execute=True):
            with capture(None, '管理 API 测试修改', actor='AI 管理 API · manage-write'):
                self.channel.name = '撤销前名称'
                self.channel.save(update_fields=['name'])
        change = ChangeSet.objects.filter(title='管理 API 测试修改').latest('pk')
        response = self.post_json(
            f'/api/ai/manage/changes/{change.pk}/undo/',
            {'confirm': True},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.channel.refresh_from_db()
        change.refresh_from_db()
        self.assertEqual(self.channel.name, '管理 API 测试频道')
        self.assertEqual(change.undone_actor, 'AI 管理 API · manage-write')

    def test_code_update_api_check_apply_and_confirmation(self):
        checked = {
            'update_available': True,
            'relation': 'newer_available',
            'requires_image': False,
            'latest': {
                'version': '26.12.28r172',
                'commit': 'a' * 40,
            },
        }
        with patch('web.code_update.check_latest', return_value=checked):
            response = self.post_json(
                '/api/ai/manage/code-update/', {'action': 'check'},
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['update_available'])

        with patch('web.code_update.apply_update') as apply:
            response = self.post_json(
                '/api/ai/manage/code-update/', {'action': 'apply'},
            )
            self.assertEqual(response.status_code, 400)
            apply.assert_not_called()
            apply.return_value = {
                'ok': True,
                'version': '26.12.28r172',
                'restart_scheduled': True,
            }
            response = self.post_json(
                '/api/ai/manage/code-update/',
                {'action': 'apply', 'confirm': True},
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['restart_scheduled'])

    def test_debug_updates_endpoint_exposes_current_and_cached_latest(self):
        with patch('web.code_update.current_info', return_value={
            'version': '26.12.28r171', 'revision': 'a' * 40,
        }), patch('web.code_update.cached_latest', return_value={
            'update_available': True,
        }):
            response = self.client.get(
                '/api/ai/updates/',
                HTTP_X_API_KEY=self.debug_secret,
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['current']['version'], '26.12.28r171')
        self.assertTrue(response.json()['latest']['update_available'])

        self.assertEqual(self.post_json(
            '/api/ai/manage/notifications/test/', {}
        ).status_code, 400)
        config = get_config()
        config.options['notification_webhook_url'] = 'https://example.test/hook'
        config.save()
        with patch('web.tasks.enqueue'), self.captureOnCommitCallbacks(execute=True):
            response = self.post_json(
                '/api/ai/manage/notifications/test/', {}
            )
        self.assertEqual(response.status_code, 200, response.content)
        event = AlertEvent.objects.filter(phase='test').latest('pk')
        self.assertIn('AI 管理 API · manage-write', event.message)

    def test_allow_write_defaults_to_false(self):
        self.assertFalse(ApiAccessKey._meta.get_field('allow_write').default)
