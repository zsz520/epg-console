import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone

from web.models import (
    ChangeSet,
    Channel,
    CrawlFailure,
    Epg,
    InspectionReport,
    PublicAccessStat,
    XmltvFeed,
)


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class DashboardPreviewTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'dashboard-admin', password='test'
        )
        self.client.force_login(self.admin)
        self.today = timezone.localdate()

    def make_channel(self, name):
        return Channel.objects.create(
            name=name,
            tvg_name=name,
            tvg_id=name,
            sort='测试',
            source='cctv',
            channel_id=f'<cctv:{name}>',
            ineed=1,
            has_epg=1,
        )

    def test_dashboard_shows_coverage_xmltv_and_change_previews(self):
        covered = self.make_channel('已覆盖频道')
        self.make_channel('无节目频道')
        start = timezone.make_aware(
            datetime.datetime.combine(self.today, datetime.time(8))
        )
        Epg.objects.create(
            channel_id=str(covered.pk),
            program_date=self.today,
            starttime=start,
            endtime=start + datetime.timedelta(hours=1),
            title='真实节目',
            descr='',
            source='cctv',
        )
        XmltvFeed.objects.create(
            name='测试 XMLTV',
            url='https://example.test/feed.xml',
            enabled=True,
            channel_count=12,
            programme_count=34,
            last_updated=timezone.now(),
        )
        ChangeSet.objects.create(
            user=self.admin,
            title='/admin/settings/',
            entries=[],
        )

        response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '今日节目覆盖')
        self.assertContains(response, '50%')
        self.assertContains(response, '1 / 2 个启用频道已有真实节目')
        self.assertContains(response, 'XMLTV 来源')
        self.assertContains(response, '测试 XMLTV')
        self.assertContains(response, '最近修改')
        self.assertContains(response, '保存系统设置')
        self.assertContains(response, '<div class="endpoint"><span>DIYP</span><a href="')
        self.assertEqual(
            [channel.name for channel in response.context['missing_channels']],
            ['无节目频道'],
        )

    def test_dashboard_coverage_and_sparse_counts_reuse_programme_totals(self):
        covered = self.make_channel('正常覆盖频道')
        sparse = self.make_channel('节目过少频道')
        self.make_channel('无节目频道')
        start = timezone.make_aware(
            datetime.datetime.combine(self.today, datetime.time(8))
        )
        for offset in range(2):
            Epg.objects.create(
                channel_id=str(covered.pk),
                program_date=self.today,
                starttime=start + datetime.timedelta(hours=offset),
                endtime=start + datetime.timedelta(hours=offset + 1),
                title=f'正常节目{offset + 1}',
                descr='',
                source='cctv',
            )
        Epg.objects.create(
            channel_id=str(sparse.pk),
            program_date=self.today,
            starttime=start,
            endtime=start + datetime.timedelta(hours=1),
            title='唯一节目',
            descr='',
            source='cctv',
        )

        response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['today_coverage']['covered'], 2)
        self.assertEqual(response.context['today_coverage']['enabled'], 3)
        self.assertEqual(response.context['sparse_programme_count'], 1)

    def test_dashboard_shows_public_api_failure_and_inspection_previews(self):
        channel = self.make_channel('预览频道')
        PublicAccessStat.objects.create(
            day=self.today,
            endpoint='diyp',
            channel_id=channel.pk,
            request_date=self.today,
            hit=True,
            status=200,
            request_count=5,
            duration_total_ms=100,
            duration_max_ms=25,
        )
        PublicAccessStat.objects.create(
            day=self.today,
            endpoint='icon',
            channel_id=0,
            request_date=self.today,
            hit=False,
            status=200,
            request_count=2,
            duration_total_ms=40,
            duration_max_ms=20,
        )
        CrawlFailure.objects.create(
            channel=channel,
            program_date=self.today,
            reason='连接超时',
        )
        InspectionReport.objects.create(
            day=self.today,
            channel_count=3,
            issues=[{'channel_id': channel.pk, 'kind': 'missing'}],
            summary={'当天无节目': 2},
        )

        response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '公开接口')
        self.assertContains(response, '抓取失败')
        self.assertContains(response, '频道体检')
        self.assertContains(response, '连接超时')
        self.assertContains(response, '当天无节目')
        self.assertContains(response, '新增频道')
        self.assertContains(response, '失败补抓')
        self.assertContains(response, '文件管理')
        self.assertContains(response, '任务中心')
        self.assertContains(response, '设置中心')
        self.assertContains(response, 'http://testserver/epg/?type=icon')
        self.assertEqual(response.context['public_stats']['total']['requests'], 7)
        self.assertTrue(any(
            row['channel_id'] == 0 and row['hits'] == 0
            for row in response.context['public_stats']['top_channels']
        ))
        self.assertEqual(response.context['failure_summary']['retryable'], 1)
        self.assertEqual(response.context['inspection_issue_count'], 2)

    def test_dashboard_hides_restricted_previews_and_quick_actions(self):
        viewer = get_user_model().objects.create_user(
            'dashboard-viewer', is_staff=True, password='test'
        )
        viewer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='web', codename='view_channel'
        ))
        self.client.force_login(viewer)

        response = self.client.get('/admin/')

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '公开接口')
        self.assertNotContains(response, '抓取失败')
        self.assertNotContains(response, '频道体检')
        self.assertNotContains(response, '新增频道')
        self.assertNotContains(response, '失败补抓')
