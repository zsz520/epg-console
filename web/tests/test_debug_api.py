import datetime
import tempfile
from pathlib import Path

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from web.api_access import create_secret
from web.models import (
    ApiAccessKey,
    Channel,
    CrawlFailure,
    Epg,
    SourceEnvironment,
    SourceHealth,
    Task,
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
            allow_web=False,
            allow_debug=True,
        )
        self.secret = create_secret(self.key)
        self.key.save()
        self.no_debug = ApiAccessKey.objects.create(
            name='normal',
            allow_diyp=True,
            allow_web=True,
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

        response = self.client.get('/api/ai/sources/cctv/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn('health_history', response.json())
        self.assertNotIn('proxy-password', response.content.decode())

        response = self.client.get('/api/ai/tasks/', **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'][0]['id'], self.task.pk)

        response = self.client.get('/api/ai/sources/missing/', **self.headers)
        self.assertEqual(response.status_code, 404)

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
