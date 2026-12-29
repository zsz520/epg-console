import datetime
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from web.api_access import create_secret
from web.models import (
    AlertEvent,
    AlertState,
    ApiAccessKey,
    CatalogChange,
    Channel,
    ChangeSet,
    CrawlFailure,
    Crawl_log,
    Epg,
    InspectionReport,
    SourceEnvironment,
    SourceHealth,
    Task,
    WebAccessLog,
    XmltvFeed,
)
from web.runtime_config import get_config


class DebugApiTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='epg-debug-api-test-'))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(lambda: self.data.exists() and __import__('shutil').rmtree(self.data, ignore_errors=True))
        self.key = ApiAccessKey.objects.create(
            name='ai-debug',
            allow_diyp=False,
            allow_debug=True,
        )
        self.secret = create_secret(self.key)
        self.key.save()
        self.no_debug = ApiAccessKey.objects.create(
            name='normal',
            allow_diyp=True,
            allow_debug=False,
        )
        self.no_debug_secret = create_secret(self.no_debug)
        self.no_debug.save()
        self.client = Client()
        self.channel = Channel.objects.create(
            name='调试频道',
            tvg_name='debug',
            tvg_id='debug',
            sort='测试',
            source='cctv',
            channel_id='<cctv:cctv1>',
            ineed=1,
            has_epg=1,
        )
        today = datetime.date.today()
        start = timezone.make_aware(datetime.datetime.combine(today, datetime.time(0, 0)))
        Epg.objects.create(
            channel_id=str(self.channel.pk),
            program_date=today,
            starttime=start,
            endtime=start + datetime.timedelta(hours=1),
            title='调试节目',
            descr='',
            source='cctv',
        )
        self.task = Task.objects.create(
            kind='epg',
            source='cctv',
            status='success',
            summary='完成 secret=task-secret',
            details=[{'channel_id': self.channel.pk, 'error': 'token=detail-secret'}],
        )
        SourceEnvironment.objects.create(
            source_id='cctv',
            proxies='socks5h://user:proxy-password@127.0.0.1:1080',
            extra_env={'API_TOKEN': 'env-secret'},
        )
        SourceHealth.objects.create(
            source_id='cctv',
            kind='epg',
            success=False,
            reason='token=health-secret',
        )
        CrawlFailure.objects.create(
            channel=self.channel,
            program_date=today,
            reason='token=failure-secret',
        )
        InspectionReport.objects.create(
            day=today,
            channel_count=1,
            issues=[{
                'channel_id': self.channel.pk,
                'name': '调试频道',
                'message': 'token=inspection-secret',
            }],
            summary={'无节目': 1},
        )
        ChangeSet.objects.create(
            title='修改 token=change-secret',
            entries=[{
                'model': 'runtimeconfig',
                'before': {'options.notification_webhook_url': 'https://hook.test/?token=change-url-secret'},
                'after': {'options.notification_webhook_url': 'https://hook.test/new'},
                'operation': 'update',
            }],
        )
        CatalogChange.objects.create(
            source='cctv',
            kind='renamed',
            old_id='token=catalog-id-secret',
            new_id='new-id',
            old_name='旧频道',
            new_name='新频道',
        )
        state = AlertState.objects.create(
            key='source:cctv:epg',
            active=True,
            message='token=alert-secret',
        )
        AlertEvent.objects.create(
            state=state,
            unique_key='alert-key-secret',
            phase='opened',
            message='token=alert-event-secret',
            error='token=alert-error-secret',
        )
        Crawl_log.objects.create(level=2, msg='token=crawl-log-secret')
        WebAccessLog.objects.create(
            method='GET',
            path='/private?token=access-secret',
            status=500,
            duration_ms=12,
            ip='192.0.2.10',
            username='tester',
            user_agent='Agent token=user-agent-secret',
        )
        XmltvFeed.objects.create(
            name='测试 XMLTV',
            url='https://example.test/epg.xml?token=xmltv-secret',
        )
        self.headers = {'HTTP_X_API_KEY': self.secret}

    def test_requires_debug_scope_and_header(self):
        response = self.client.get('/api/ai/status/')
        self.assertEqual(response.status_code, 401)
        response = self.client.get(
            '/api/ai/status/',
            HTTP_X_API_KEY=self.no_debug_secret,
        )
        self.assertEqual(response.status_code, 401)
        response = self.client.get(
            '/api/ai/status/',
            {'key': self.secret},
        )
        self.assertEqual(response.status_code, 401)
        response = self.client.post('/api/ai/status/', **self.headers)
        self.assertEqual(response.status_code, 405)

    def test_status_sources_channels_and_config_are_safe(self):
        response = self.client.get('/api/ai/status/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertEqual(response['Referrer-Policy'], 'no-referrer')
        self.assertIn('counts', response.json())
        self.assertEqual(response.json()['service'], 'epg-console')
        self.assertIn('revision', response.json()['build'])
        self.assertGreaterEqual(response.json()['counts']['missing_logos'], 1)
        self.assertIn('process_uptime_seconds', response.json()['server'])

        response = self.client.get('/api/ai/version/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('version', response.json())
        self.assertIn('revision', response.json())

        response = self.client.get('/api/ai/', **self.headers)
        self.assertEqual(response.status_code, 200)
        paths = {
            item['path']
            for item in response.json()['debug_endpoints']
        }
        self.assertIn('/api/ai/channels/{channel_id}/', paths)
        self.assertIn('/api/ai/notifications/', paths)
        self.assertIn('/api/ai/logs/public/', paths)

        response = self.client.get('/api/ai/sources/', **self.headers)
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        self.assertNotIn('proxy-password', text)
        self.assertNotIn('env-secret', text)
        self.assertNotIn('health-secret', text)
        self.assertIn('proxy_count', text)
        self.assertIn('future_days', text)

        response = self.client.get('/api/ai/channels/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'][0]['name'], '调试频道')
        self.assertEqual(response.json()['results'][0]['today_programmes'], 1)

        response = self.client.get('/api/ai/config/', **self.headers)
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        self.assertNotIn('git_push_token', text)
        self.assertNotIn('notification_webhook_url', text)
        self.assertIn('catalog_retry_delay_seconds', response.json()['options'])

        response = self.client.get('/api/ai/sources/cctv/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('health_history', response.json())
        self.assertNotIn('proxy-password', response.content.decode())

        response = self.client.get('/api/ai/tasks/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'][0]['id'], self.task.pk)

        response = self.client.get('/api/ai/sources/missing/', **self.headers)
        self.assertEqual(response.status_code, 404)

    def test_channel_diagnostics_match_backend_data(self):
        response = self.client.get(
            f'/api/ai/channels/{self.channel.pk}/',
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['mapping'][0]['source'], 'cctv')
        self.assertEqual(payload['programme_dates'][0]['count'], 1)
        self.assertEqual(payload['unresolved_failures'][0]['attempts'], 0)

        response = self.client.get(
            f'/api/ai/channels/{self.channel.pk}/programmes/',
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(response.json()['count'], 1)
        self.assertEqual(response.json()['results'][0]['title'], '调试节目')
        self.assertEqual(
            self.client.get(
                f'/api/ai/channels/{self.channel.pk}/programmes/',
                {'date': 'bad-date'},
                **self.headers,
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.get('/api/ai/channels/999999/', **self.headers).status_code,
            404,
        )

    def test_version_reads_image_build_metadata(self):
        with tempfile.TemporaryDirectory(prefix='epg-build-info-') as directory:
            base = Path(directory)
            (base / 'VERSION').write_text('26.12.27r136\n', encoding='utf-8')
            (base / 'build-info.json').write_text(
                json.dumps({
                    'revision': 'abcdef1234567890abcdef1234567890abcdef12',
                    'built_at': '2026-12-27T03:00:00Z',
                }),
                encoding='utf-8',
            )
            with patch.dict(os.environ, {
                'EPG_BUILD_REVISION': '',
                'EPG_BUILD_TIME': '',
            }), override_settings(
                BASE_DIR=str(base),
            ):
                response = self.client.get('/api/ai/version/', **self.headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['version'], '26.12.27r136')
        self.assertEqual(payload['revision_source'], 'image')
        self.assertEqual(payload['short_revision'], 'abcdef123456')
        self.assertEqual(payload['built_at'], '2026-12-27T03:00:00Z')

    def test_management_workspace_diagnostics_are_safe(self):
        endpoints = {
            '/api/ai/xmltv/': 'xmltv-secret',
            '/api/ai/inspections/': 'inspection-secret',
            '/api/ai/changes/': 'change-url-secret',
            '/api/ai/catalog-changes/': 'catalog-id-secret',
            '/api/ai/notifications/': 'alert-event-secret',
            '/api/ai/logs/crawl/': 'crawl-log-secret',
            '/api/ai/logs/access/': 'access-secret',
            '/api/ai/logs/public/': 'access-secret',
        }
        for path, secret in endpoints.items():
            with self.subTest(path=path):
                response = self.client.get(path, **self.headers)
                self.assertEqual(response.status_code, 200)
                text = response.content.decode()
                self.assertNotIn(secret, text)
                self.assertEqual(response['Cache-Control'], 'private, no-store')
        response = self.client.get('/api/ai/notifications/', **self.headers)
        self.assertTrue(response.json()['webhook_configured'] is False)
        response = self.client.get('/api/ai/logs/access/', **self.headers)
        self.assertNotIn('192.0.2.10', response.content.decode())
        self.assertNotIn('user-agent-secret', response.content.decode())

        feed = XmltvFeed.objects.get(name='测试 XMLTV')
        feed.user_agent = 'Custom XMLTV agent secret'
        feed.diyp_fallback_enabled = False
        feed.save(update_fields=['user_agent', 'diyp_fallback_enabled'])
        config = get_config()
        config.options = {
            **(config.options or {}),
            'xmltv_retain_days': 11,
        }
        config.save()
        response = self.client.get('/api/ai/xmltv/', **self.headers)
        payload = response.json()
        self.assertEqual(payload['retention_days'], 11)
        self.assertTrue(payload['results'][0]['custom_user_agent'])
        self.assertFalse(payload['results'][0]['diyp_fallback_enabled'])
        self.assertNotIn('Custom XMLTV agent secret', response.content.decode())

        report = InspectionReport.objects.first()
        change = ChangeSet.objects.first()
        for path in (
            f'/api/ai/inspections/{report.pk}/',
            f'/api/ai/changes/{change.pk}/',
        ):
            response = self.client.get(path, **self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('secret', response.content.decode())

    def test_task_detail_and_log_redact_secrets(self):
        log = self.data / 'tasks'
        log.mkdir(parents=True)
        (log / f'{self.task.pk}.log').write_text(
            'socks5h://user:proxy-password@127.0.0.1:1080\n'
            'Authorization: Bearer bearer-secret\n'
            'https://example.test/path?token=url-secret\n'
            'token=log-secret\n',
            encoding='utf-8',
        )
        response = self.client.get(
            f'/api/ai/tasks/{self.task.pk}/',
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        self.assertNotIn('detail-secret', text)
        self.assertNotIn('task-secret', text)
        self.assertIn('***', text)

        response = self.client.get(
            f'/api/ai/tasks/{self.task.pk}/log/',
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        for secret in (
            'proxy-password', 'bearer-secret', 'url-secret', 'log-secret',
        ):
            self.assertNotIn(secret, text)
        self.assertIn('[地址]', text)

    def test_failures_are_listed_without_reasons_leaking(self):
        response = self.client.get('/api/ai/failures/', **self.headers)
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        self.assertNotIn('failure-secret', text)
        self.assertIn('调试频道', text)

    def test_rate_limit(self):
        config = get_config()
        config.options = {
            **(config.options or {}),
            'debug_rate_limit_per_minute': 1,
        }
        config.save()
        first = self.client.get('/api/ai/status/', **self.headers)
        second = self.client.get('/api/ai/status/', **self.headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        self.assertIn('Retry-After', second)
