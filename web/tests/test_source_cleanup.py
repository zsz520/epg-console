import datetime
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from web.models import CatalogChange, Channel, Channel_list, Epg, SourceHealth
from web.source_cleanup import apply, preview, snapshot

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
ACTIVE = {
    'cctv': SimpleNamespace(name='央视'),
    'xmltv': SimpleNamespace(name='XMLTV'),
}


@override_settings(STORAGES=STATIC)
class SourceCleanupBase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('cleanup-admin', password='test')
        self.active = Channel_list.objects.create(
            source='cctv', out_channel_id='cctv1', out_name='CCTV1',
            normalized_name='CCTV1', is_alive=True,
        )
        self.xmltv = Channel_list.objects.create(
            source='xmltv', out_channel_id='1:one', out_name='XML 频道',
            normalized_name='XML 频道', is_alive=True,
        )
        self.old_alive = Channel_list.objects.create(
            source='retired', out_channel_id='old-1', out_name='旧频道一',
            normalized_name='旧频道一', is_alive=True,
        )
        self.old_inactive = Channel_list.objects.create(
            source='retired', out_channel_id='old-2', out_name='旧频道二',
            normalized_name='旧频道二', is_alive=False,
        )
        self.channel = Channel.objects.create(
            name='仍引用旧来源的频道', tvg_name='legacy', tvg_id='legacy',
            sort='测试', source='cctv', channel_id='<cctv:cctv1>',
            ineed=1, has_epg=1,
        )
        Channel.objects.filter(pk=self.channel.pk).update(
            channel_id='<cctv:cctv1><retired:old-1>'
        )
        self.health = SourceHealth.objects.create(
            source_id='retired', kind='catalog', success=True,
        )
        self.change = CatalogChange.objects.create(
            source='retired', kind='removed', old_id='old-1', old_name='旧频道一',
        )


@override_settings(STORAGES=STATIC)
class SourceCleanupTests(SourceCleanupBase):
    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_snapshot_counts_only_unregistered_source_rows_and_references(self, _):
        state = snapshot()
        self.assertEqual(state['summary'], {
            'source_count': 1,
            'catalog_count': 2,
            'channel_count': 1,
            'pending_changes': 1,
        })
        item = state['items'][0]
        self.assertEqual(item['source'], 'retired')
        self.assertEqual((item['alive_count'], item['inactive_count']), (1, 1))
        self.assertEqual(item['channel_examples'], [{'pk': self.channel.pk, 'name': self.channel.name}])

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_apply_deletes_only_orphan_catalogue_and_keeps_channel_health_history(self, _):
        items, token = preview(self.user)
        self.assertEqual(len(items), 1)
        result = apply(token, self.user)
        self.assertEqual(result, {
            'sources': 1, 'catalog_rows': 2, 'pending_changes': 1, 'channel_count': 1,
        })
        self.assertFalse(Channel_list.objects.filter(source='retired').exists())
        self.assertTrue(Channel_list.objects.filter(pk=self.active.pk).exists())
        self.assertTrue(Channel_list.objects.filter(pk=self.xmltv.pk).exists())
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.channel_id, '<cctv:cctv1><retired:old-1>')
        self.assertTrue(SourceHealth.objects.filter(pk=self.health.pk).exists())
        self.change.refresh_from_db()
        self.assertEqual((self.change.status, self.change.handled_by_id), ('dismissed', self.user.pk))

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_changed_catalogue_or_other_user_invalidates_confirmation(self, _):
        _, token = preview(self.user)
        other = get_user_model().objects.create_superuser('other-cleanup', password='test')
        with self.assertRaises(ValidationError):
            apply(token, other)
        Channel_list.objects.create(
            source='retired', out_channel_id='old-3', out_name='新变化',
            normalized_name='新变化', is_alive=True,
        )
        with self.assertRaises(ValidationError):
            apply(token, self.user)
        self.assertEqual(Channel_list.objects.filter(source='retired').count(), 3)

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, ['retired.py：Python 语法错误']))
    def test_registry_errors_need_explicit_acknowledgement(self, _):
        _, token = preview(self.user)
        with self.assertRaises(ValidationError):
            apply(token, self.user)
        self.assertEqual(Channel_list.objects.filter(source='retired').count(), 2)
        result = apply(token, self.user, allow_errors=True)
        self.assertEqual(result['catalog_rows'], 2)

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_preview_requires_orphan_rows(self, _):
        Channel_list.objects.filter(source='retired').delete()
        with self.assertRaises(ValidationError):
            preview(self.user)


@override_settings(STORAGES=STATIC)
class SourceCleanupViewTests(SourceCleanupBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_source_health_page_preview_and_confirm_flow(self, _):
        page = self.client.get('/admin/source-health/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '失效来源目录')
        self.assertContains(page, 'retired')
        self.assertContains(page, '预览清理')
        preview_response = self.client.post('/admin/source-health/', {'action': 'preview-cleanup'})
        self.assertEqual(preview_response.status_code, 200)
        self.assertContains(preview_response, '确认清理')
        self.assertTrue(preview_response.context['cleanup_token'])
        self.assertContains(preview_response, '频道体检')
        without_confirm = self.client.post('/admin/source-health/', {
            'action': 'confirm-cleanup',
            'token': preview_response.context['cleanup_token'],
        })
        self.assertEqual(without_confirm.status_code, 200)
        self.assertEqual(Channel_list.objects.filter(source='retired').count(), 2)
        confirmed = self.client.post('/admin/source-health/', {
            'action': 'confirm-cleanup',
            'token': preview_response.context['cleanup_token'],
            'confirmed': 'on',
        })
        self.assertEqual(confirmed.status_code, 302)
        self.assertFalse(Channel_list.objects.filter(source='retired').exists())

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_confirm_cleanup_redirect_preserves_health_filters(self, _):
        filtered_url = (
            '/admin/source-health/?q=retired&status=success&category=timeout'
            '&per_page=25&page=2'
        )
        preview_response = self.client.post(
            filtered_url, {'action': 'preview-cleanup'},
        )
        self.assertEqual(preview_response.status_code, 200)
        response = self.client.post(filtered_url, {
            'action': 'confirm-cleanup',
            'token': preview_response.context['cleanup_token'],
            'confirmed': 'on',
        })
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response['Location'])
        self.assertEqual(location.path, '/admin/source-health/')
        self.assertEqual(parse_qs(location.query), {
            'q': ['retired'],
            'status': ['success'],
            'category': ['timeout'],
            'per_page': ['25'],
            'page': ['2'],
        })

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_source_health_and_dashboard_show_sparse_programme_alert(self, _):
        day = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
        Epg.objects.create(
            channel_id=str(self.channel.pk), program_date=day, starttime=start,
            endtime=start + datetime.timedelta(hours=1), title='单条节目',
            descr='', source='cctv',
        )
        page = self.client.get('/admin/source-health/')
        self.assertContains(page, '节目条数异常')
        self.assertContains(page, self.channel.name)
        self.assertContains(page, '1 条')
        dashboard = self.client.get('/admin/')
        self.assertContains(dashboard, '今日节目异常')
        self.assertContains(dashboard, '1 个频道')

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, ['retired.py：Python 语法错误']))
    def test_registry_error_warning_requires_extra_confirmation(self, _):
        preview_response = self.client.post('/admin/source-health/', {'action': 'preview-cleanup'})
        token = preview_response.context['cleanup_token']
        self.assertContains(preview_response, '当前存在来源加载错误')
        failed = self.client.post('/admin/source-health/', {
            'action': 'confirm-cleanup', 'token': token, 'confirmed': 'on',
        })
        self.assertEqual(failed.status_code, 200)
        self.assertEqual(Channel_list.objects.filter(source='retired').count(), 2)
        ok = self.client.post('/admin/source-health/', {
            'action': 'confirm-cleanup', 'token': token,
            'confirmed': 'on', 'confirmed_errors': 'on',
        })
        self.assertEqual(ok.status_code, 302)
        self.assertFalse(Channel_list.objects.filter(source='retired').exists())

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_view_permission_without_delete_cannot_preview_or_see_button(self, _):
        staff = get_user_model().objects.create_user('health-viewer', password='test', is_staff=True)
        staff.user_permissions.set(Permission.objects.filter(
            content_type__app_label='web', codename='view_sourcehealth'
        ))
        self.client.force_login(staff)
        page = self.client.get('/admin/source-health/')
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, '预览清理')
        response = self.client.post('/admin/source-health/', {'action': 'preview-cleanup'})
        self.assertEqual(response.status_code, 403)

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_cleanup_post_requires_csrf(self, _):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        page = client.get('/admin/source-health/')
        self.assertEqual(page.status_code, 200)
        csrf = page.cookies['csrftoken'].value
        denied = client.post('/admin/source-health/', {'action': 'preview-cleanup'})
        self.assertEqual(denied.status_code, 403)
        allowed = client.post(
            '/admin/source-health/', {'action': 'preview-cleanup'},
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(allowed.status_code, 200)

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_preview_of_unloaded_source_gives_actionable_message(self, _):
        response = self.client.post(
            '/admin/sources/preview/',
            data=json.dumps({
                'channel_id': self.channel.pk,
                'source': 'retired',
                'identifier': 'old-1',
                'date': timezone.localdate().isoformat(),
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        message = response.json()['error']
        self.assertIn('来源 retired 当前未加载', message)
        self.assertIn('来源健康状态', message)

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_preview_of_inactive_catalogue_row_is_specific(self, _):
        row = Channel_list.objects.create(
            source='cctv', out_channel_id='cctv-old', out_name='已下架频道',
            normalized_name='已下架频道', is_alive=False,
        )
        response = self.client.post(
            '/admin/sources/preview/',
            data=json.dumps({'catalog_id': row.pk, 'date': timezone.localdate().isoformat()}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('已下架', response.json()['error'])

    @patch('crawl.source_registry.discover', return_value=(ACTIVE, []))
    def test_no_cleanup_panel_without_orphan_catalogue_rows(self, _):
        Channel_list.objects.filter(source='retired').delete()
        page = self.client.get('/admin/source-health/')
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, '失效来源目录')
