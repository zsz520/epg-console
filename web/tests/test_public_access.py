import datetime
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from web.api_access import create_secret
from web.catalog import name_key
from web.models import (
    ApiAccessKey,
    Channel,
    Channel_list,
    Epg,
    LogoMapping,
    PublicAccessStat,
    WebAccessLog,
)
from web.observability import prune_access_logs
from web.public_stats import OTHER_DATE
from web.runtime_config import get_config


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class PublicAccessTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='public-access-'))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.data, True)
        self.config = get_config()
        self.config.options = {
            **(self.config.options or {}),
            'diyp_rate_limit_enabled': False,
            'access_log_enabled': True,
        }
        self.config.save()
        self.today = timezone.localdate()
        self.channel = Channel.objects.create(
            name='测试频道',
            tvg_name='测试频道',
            tvg_id='测试频道',
            sort='测试',
            source='cctv',
            channel_id='<cctv:test>',
            logo='/logo/test-channel.png',
            ineed=1,
            has_epg=1,
        )
        start = timezone.make_aware(
            datetime.datetime.combine(self.today, datetime.time(8))
        )
        Epg.objects.create(
            channel_id=str(self.channel.pk),
            program_date=self.today,
            starttime=start,
            endtime=start + datetime.timedelta(hours=1),
            title='测试节目',
            descr='',
            source='cctv',
        )

    def test_icon_endpoint_uses_mapping_without_programme_query(self):
        Epg.objects.all().delete()
        LogoMapping.objects.create(
            channel_name='测试频道4K',
            logo_url='https://logo.test/test-4k.png',
        )

        response = self.client.get('/epg/', {
            'type': 'icon',
            'ch': '测试频道4K',
        })

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['tvg_name'], '测试频道4K')
        self.assertEqual(payload['icon'], 'https://logo.test/test-4k.png')
        self.assertNotIn('epg_data', payload)

    def test_icon_endpoint_uses_channel_xmltv_and_default_logo(self):
        response = self.client.get('/epg/', {
            'type': 'icon',
            'ch': '测试频道',
        })
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/test-channel.png',
        )

        Channel_list.objects.create(
            source='xmltv',
            out_channel_id='1:catalog',
            out_name='目录频道',
            normalized_name=name_key('目录频道'),
            logo='https://logo.test/catalog.png',
            is_alive=1,
        )
        response = self.client.get('/epg/', {
            'type': 'icon',
            'ch': '目录频道',
        })
        self.assertEqual(
            response.json()['icon'],
            'https://logo.test/catalog.png',
        )

        self.config.options = {
            **self.config.options,
            'diyp_default_logo': 'https://logo.test/default.png',
            'diyp_default_logo_enabled': True,
        }
        self.config.save()
        response = self.client.get('/epg/', {
            'type': 'icon',
            'ch': '完全未匹配的频道',
        })
        self.assertEqual(
            response.json()['icon'],
            'https://logo.test/default.png',
        )
        self.assertTrue(
            PublicAccessStat.objects.filter(
                endpoint='icon',
                channel_id=0,
                hit=False,
            ).exists()
        )

    def test_icon_endpoint_obeys_diyp_access_controls(self):
        self.config.options['diyp_key_required'] = True
        self.config.save()
        denied = self.client.get('/epg/', {
            'type': 'icon',
            'ch': '测试频道',
        })
        self.assertEqual(denied.status_code, 401)

        key = ApiAccessKey.objects.create(
            name='icon-key',
            allow_diyp=True,
            allow_debug=False,
        )
        secret = create_secret(key)
        key.save()
        allowed = self.client.get(
            '/epg/',
            {'type': 'icon', 'ch': '测试频道'},
            HTTP_X_API_KEY=secret,
        )
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(
            allowed.json()['icon'],
            'http://testserver/logo/test-channel.png',
        )

        self.config.options['diyp_enabled'] = False
        self.config.save()
        disabled = self.client.get(
            '/epg/',
            {'type': 'icon', 'ch': '测试频道'},
            HTTP_X_API_KEY=secret,
        )
        self.assertEqual(disabled.status_code, 403)

    def test_invalid_icon_type_returns_bad_request(self):
        response = self.client.get('/epg/', {
            'type': 'unknown',
            'ch': '测试频道',
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('type', response.json()['error'])

    def test_icon_endpoint_preserves_literal_plus_in_channel_name(self):
        plus = Channel.objects.create(
            name='CCTV5+',
            tvg_name='CCTV5+',
            tvg_id='CCTV5+',
            sort='央视',
            source='cctv',
            channel_id='<cctv:cctv5plus>',
            logo='/logo/cctv5plus.png',
            ineed=1,
            has_epg=1,
        )
        response = self.client.get('/epg/?type=icon&ch=CCTV5+')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()['icon'],
            'http://testserver/logo/cctv5plus.png',
        )
        self.assertTrue(PublicAccessStat.objects.filter(
            endpoint='icon',
            channel_id=plus.pk,
            hit=True,
        ).exists())

    def test_public_stats_aggregate_hits_and_misses_without_query_text(self):
        PublicAccessStat.objects.all().delete()
        WebAccessLog.objects.all().delete()
        secret = '绝不能保存的原始频道文本'
        day = self.today.strftime('%Y%m%d')
        for _ in range(2):
            response = self.client.get('/epg/', {
                'ch': '测试频道',
                'date': day,
            })
            self.assertEqual(response.status_code, 200)
        self.client.get('/epg/', {'ch': secret, 'date': day})
        self.client.get('/epg/', {'type': 'icon', 'ch': '测试频道'})
        self.client.get('/epg/', {'type': 'icon', 'ch': secret})

        rows = list(PublicAccessStat.objects.order_by(
            'endpoint', 'hit', 'channel_id',
        ).values(
            'endpoint', 'channel_id', 'request_date', 'hit', 'status',
            'request_count',
        ))
        self.assertEqual(rows, [
            {
                'endpoint': 'diyp',
                'channel_id': 0,
                'request_date': self.today,
                'hit': False,
                'status': 200,
                'request_count': 1,
            },
            {
                'endpoint': 'diyp',
                'channel_id': self.channel.pk,
                'request_date': self.today,
                'hit': True,
                'status': 200,
                'request_count': 2,
            },
            {
                'endpoint': 'icon',
                'channel_id': 0,
                'request_date': self.today,
                'hit': False,
                'status': 200,
                'request_count': 1,
            },
            {
                'endpoint': 'icon',
                'channel_id': self.channel.pk,
                'request_date': self.today,
                'hit': True,
                'status': 200,
                'request_count': 1,
            },
        ])
        self.assertNotIn(secret, str(list(PublicAccessStat.objects.values())))
        self.assertNotIn(secret, str(list(WebAccessLog.objects.values())))
        self.assertTrue(all(
            path == '/epg/'
            for path in WebAccessLog.objects.values_list('path', flat=True)
        ))

    def test_public_stats_follow_access_log_switch(self):
        self.config.options['access_log_enabled'] = False
        self.config.save()
        PublicAccessStat.objects.all().delete()
        WebAccessLog.objects.all().delete()

        response = self.client.get('/epg/', {'ch': '测试频道'})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(WebAccessLog.objects.exists())
        self.assertFalse(PublicAccessStat.objects.exists())

    def test_far_request_dates_share_one_bounded_stat_bucket(self):
        PublicAccessStat.objects.all().delete()
        far = (self.today - datetime.timedelta(days=400)).strftime('%Y%m%d')
        response = self.client.get('/epg/', {
            'ch': '测试频道',
            'date': far,
        })
        self.assertEqual(response.status_code, 200)
        stat = PublicAccessStat.objects.get(
            endpoint='diyp',
            channel_id=self.channel.pk,
        )
        self.assertEqual(stat.request_date, OTHER_DATE)

    def test_access_log_page_and_ai_api_show_aggregates(self):
        secret = '页面不能出现的原始频道名'
        self.client.get('/epg/', {'ch': '测试频道'})
        self.client.get('/epg/', {'ch': secret})

        admin = get_user_model().objects.create_superuser(
            'public-stats-admin',
            password='test-only',
        )
        self.client.force_login(admin)
        page = self.client.get('/admin/access-logs/', {'day': self.today.isoformat()})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '公开接口统计')
        self.assertContains(page, 'DIYP 节目单')
        self.assertContains(page, '测试频道')
        self.assertNotContains(page, secret)

        debug_key = ApiAccessKey.objects.create(
            name='public-stats-debug',
            allow_debug=True,
            allow_diyp=False,
        )
        debug_secret = create_secret(debug_key)
        debug_key.save()
        response = self.client.get(
            '/api/ai/logs/public/',
            {'date': self.today.isoformat()},
            HTTP_X_API_KEY=debug_secret,
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['totals']['requests'], 2)
        self.assertFalse(payload['privacy']['stores_query_text'])
        self.assertFalse(payload['privacy']['stores_channel_name'])
        self.assertNotIn(secret, response.content.decode())
        self.assertTrue(any(
            row['channel_id'] == self.channel.pk
            for row in payload['channels']
        ))

    def test_public_stats_pruned_with_access_log_retention(self):
        old = self.today - datetime.timedelta(days=30)
        PublicAccessStat.objects.create(
            day=old,
            endpoint='diyp',
            channel_id=0,
            request_date=old,
            hit=False,
            status=200,
            request_count=1,
            duration_total_ms=10,
            duration_max_ms=10,
        )
        prune_access_logs({
            'access_log_retention_days': 7,
            'access_log_max_rows': 20000,
        })
        self.assertFalse(PublicAccessStat.objects.filter(day=old).exists())
