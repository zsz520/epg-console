import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from web.models import ChangeSet, Channel, Epg, XmltvFeed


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
