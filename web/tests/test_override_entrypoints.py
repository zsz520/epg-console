import datetime
import json
import tempfile
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from web.admin import ChannelAdmin
from web.models import Channel, Epg, InspectionReport, Task
from web.runtime_config import get_config

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


@override_settings(STORAGES=STATIC)
class OverrideEntrypointTests(TestCase):
    def setUp(self):
        get_config()
        self.user = get_user_model().objects.create_superuser('override-entry', password='test')
        self.client.force_login(self.user)
        self.channel = Channel.objects.create(
            name='测试频道', tvg_name='test', tvg_id='test', source='cctv',
            channel_id='<cctv:test>', sort='央视', ineed=1, has_epg=1,
        )
        self.day = timezone.localdate()

    def test_task_detail_retries_only_failed_channels(self):
        other = Channel.objects.create(
            name='失败频道', tvg_name='failed', tvg_id='failed', source='cctv',
            channel_id='<cctv:failed>', sort='央视', ineed=1, has_epg=1,
        )
        task = Task.objects.create(
            kind='epg_override', status='partial',
            params={'date': self.day.isoformat(), 'scope': 'channels',
                    'channel_ids': [self.channel.pk, other.pk], 'force': True},
            details=[
                {'override': True, 'channel_id': self.channel.pk, 'name': self.channel.name,
                 'date': self.day.isoformat(), 'status': 'success', 'saved': 12},
                {'override': True, 'channel_id': other.pk, 'name': other.name,
                 'date': self.day.isoformat(), 'status': 'failed', 'error': '上游失败'},
            ],
        )
        response = self.client.post(f'/admin/operations/{task.pk}/', {'action': 'retry-failed'})
        self.assertEqual(response.status_code, 302)
        retry = Task.objects.filter(kind='epg_override').order_by('-pk').first()
        self.assertEqual(retry.pk != task.pk, True)
        self.assertEqual(retry.params['date'], self.day.isoformat())
        self.assertEqual(retry.params['scope'], 'channels')
        self.assertEqual(retry.params['channel_ids'], [other.pk])
        self.assertContains(self.client.get(f'/admin/operations/{task.pk}/'), '重试失败频道')

    def test_task_detail_retry_groups_failed_channels_by_date(self):
        other = Channel.objects.create(
            name='另一失败频道', tvg_name='failed2', tvg_id='failed2', source='cctv',
            channel_id='<cctv:failed2>', sort='央视', ineed=1, has_epg=1,
        )
        next_day = self.day + datetime.timedelta(days=1)
        task = Task.objects.create(
            kind='epg_override', status='partial',
            params={'date': self.day.isoformat(), 'end_date': next_day.isoformat(),
                    'scope': 'channels', 'channel_ids': [self.channel.pk, other.pk], 'force': True},
            details=[
                {'override': True, 'channel_id': self.channel.pk, 'name': self.channel.name,
                 'date': self.day.isoformat(), 'status': 'failed', 'error': '失败一'},
                {'override': True, 'channel_id': other.pk, 'name': other.name,
                 'date': next_day.isoformat(), 'status': 'failed', 'error': '失败二'},
            ],
        )
        response = self.client.post(f'/admin/operations/{task.pk}/', {'action': 'retry-failed'})
        self.assertEqual(response.status_code, 302)
        retries = list(Task.objects.filter(kind='epg_override').exclude(pk=task.pk))
        self.assertEqual(len(retries), 2)
        by_date = {row.params['date']: row.params['channel_ids'] for row in retries}
        self.assertEqual(by_date, {self.day.isoformat(): [self.channel.pk],
                                   next_day.isoformat(): [other.pk]})

    def test_channel_inspection_override_uses_report_date(self):
        report = InspectionReport.objects.create(
            user=self.user, day=self.day, channel_count=1,
            issues=[{'channel_id': self.channel.pk, 'name': self.channel.name,
                     'kind': 'sparse', 'label': '节目条数异常', 'message': '仅 1 条', 'level': 'error'}],
        )
        response = self.client.post('/admin/channel-inspection/', {
            'action': 'override', 'report': report.pk, 'channel_ids': [self.channel.pk],
        })
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(kind='epg_override')
        self.assertEqual(task.params['date'], self.day.isoformat())
        self.assertEqual(task.params['scope'], 'channels')
        self.assertEqual(task.params['channel_ids'], [self.channel.pk])

    @patch('crawl.source_registry.discover', return_value=({}, []))
    def test_source_health_recrawls_sparse_channels(self, _):
        start = timezone.make_aware(datetime.datetime.combine(self.day, datetime.time.min))
        Epg.objects.create(
            channel_id=str(self.channel.pk), program_date=self.day, starttime=start,
            endtime=start + datetime.timedelta(hours=1), title='单条节目', descr='', source='cctv',
        )
        response = self.client.post('/admin/source-health/', {'action': 'recrawl-sparse'})
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(kind='epg_override')
        self.assertEqual(task.params['channel_ids'], [self.channel.pk])
        self.assertEqual(task.params['date'], self.day.isoformat())

    def test_source_environment_override_saves_and_enqueues_source_scope(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(DATA_DIR=folder):
            response = self.client.post('/admin/source-environments/cctv/', {
                'proxies': '', 'extra_env': '', 'workers': '1', 'revision': '', 'action': 'override',
            })
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(kind='epg_override')
        self.assertEqual(task.source, 'cctv')
        self.assertEqual(task.params['scope'], 'sources')
        self.assertEqual(task.params['sources'], ['cctv'])
        self.assertIn('来源 cctv', task.source_label)

    def test_channel_admin_bulk_override_action_creates_task(self):
        admin_obj = ChannelAdmin(Channel, AdminSite())
        request = RequestFactory().post('/admin/web/channel/')
        request.user = self.user
        with patch.object(admin_obj, 'message_user'):
            admin_obj.override_selected(request, Channel.objects.filter(pk=self.channel.pk))
        task = Task.objects.get(kind='epg_override')
        self.assertEqual(task.params['scope'], 'channels')
        self.assertEqual(task.params['channel_ids'], [self.channel.pk])
        self.assertEqual(task.params['date'], self.day.isoformat())

    def test_override_preview_reports_channel_date_count_and_errors(self):
        next_day = self.day + datetime.timedelta(days=1)
        response = self.client.post('/admin/operations/override-preview/', data=json.dumps({
            'date': self.day.isoformat(), 'end_date': next_day.isoformat(),
            'scope': 'channels', 'channel_ids': [self.channel.pk],
        }), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual((data['channels'], data['jobs'], data['dates']), (1, 2, 2))
        bad = self.client.post('/admin/operations/override-preview/', data=json.dumps({
            'date': self.day.isoformat(), 'scope': 'channels', 'channel_ids': [],
        }), content_type='application/json')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('error', bad.json())

    def test_task_center_filters_by_kind_status_and_query(self):
        backup = Task.objects.create(kind='backup', status='success', summary='备份完成')
        override = Task.objects.create(
            kind='epg_override', status='partial', summary='覆盖重抓失败一项',
            params={'date': self.day.isoformat(), 'scope': 'channels',
                    'channel_ids': [self.channel.pk]},
        )
        response = self.client.get('/admin/operations/', {
            'task_kind': 'epg_override', 'task_status': 'partial', 'q': '覆盖',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([task.pk for task in response.context['tasks']], [override.pk])
        by_params = self.client.get('/admin/operations/', {'q': 'channel_ids'})
        self.assertIn(override.pk, [task.pk for task in by_params.context['tasks']])
