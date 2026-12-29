import html
import re

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings

from web.models import (
    AlertEvent,
    AlertState,
    CatalogChange,
    ChangeSet,
    Channel,
    Channel_list,
    Task,
    WebAccessLog,
)
from web.options import options
from web.pagination import (
    DEFAULT_PAGE_SIZE,
    PAGE_SIZE_OPTIONS,
    requested_page_size,
)


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class SharedPaginationTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'pagination-admin', password='test'
        )
        self.client.force_login(self.admin)

    def test_page_size_validation_uses_shared_options(self):
        factory = RequestFactory()
        self.assertEqual(DEFAULT_PAGE_SIZE, 50)
        self.assertEqual(PAGE_SIZE_OPTIONS, (25, 50, 100, 200, 500))
        self.assertEqual(requested_page_size(factory.get('/', {'per_page': '25'})), 25)
        self.assertEqual(requested_page_size(factory.get('/', {'per_page': '15'})), 50)
        self.assertEqual(requested_page_size(factory.get('/', {'per_page': 'bad'})), 50)

    def test_admin_changelists_use_shared_page_size_control(self):
        for index in range(60):
            Channel.objects.create(
                name=f'频道{index + 1:02d}',
                tvg_name=f'频道{index + 1:02d}',
                tvg_id=f'频道{index + 1:02d}',
                sort='测试',
                source='cctv',
                channel_id=f'<cctv:{index + 1}>',
                ineed=0,
                has_epg=0,
            )
            Channel_list.objects.create(
                source='test',
                out_channel_id=str(index + 1),
                out_name=f'来源频道{index + 1:02d}',
                normalized_name=f'来源频道{index + 1:02d}',
                inner_channel_id=index + 1,
                is_alive=1,
            )

        channel_page = self.client.get('/admin/web/channel/?per_page=25')
        self.assertEqual(channel_page.status_code, 200)
        self.assertContains(channel_page, 'data-page-size-select')
        self.assertContains(channel_page, 'selected>25 条')
        self.assertContains(channel_page, '第 1 / 3 页')
        self.assertContains(channel_page, 'per_page=100')

        invalid = self.client.get('/admin/web/channel/?per_page=15')
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, 'selected>50 条')
        self.assertContains(invalid, '第 1 / 2 页')
        self.assertNotContains(invalid, 'selected>15 条')

        catalog_admin = self.client.get('/admin/web/channel_list/?per_page=25')
        self.assertEqual(catalog_admin.status_code, 200)
        self.assertContains(catalog_admin, 'data-page-size-select')
        self.assertContains(catalog_admin, 'selected>25 条')
        self.assertContains(catalog_admin, '第 1 / 3 页')

    def test_catalog_admin_next_page_keeps_all_filters(self):
        for index in range(60):
            matches = index < 30
            Channel_list.objects.create(
                source='test' if matches else 'other',
                out_channel_id=str(index + 1),
                out_name=f'目录频道{index + 1:02d}',
                normalized_name=f'目录频道{index + 1:02d}',
                category='新闻' if matches else '其他',
                inner_channel_id=index + 1,
                is_alive=1,
            )
        query = (
            'source__exact=test&is_alive__exact=1&'
            'category__exact=%E6%96%B0%E9%97%BB&per_page=25'
        )
        first = self.client.get('/admin/web/channel_list/?' + query)
        self.assertEqual(first.status_code, 200)
        next_match = re.search(
            r'<a href="([^"]+)"[^>]*>下一页</a>'.encode(),
            first.content,
        )
        self.assertIsNotNone(next_match)
        next_url = html.unescape(next_match.group(1).decode())
        self.assertIn('source__exact=test', next_url)
        self.assertIn('is_alive__exact=1', next_url)
        self.assertIn('category__exact=', next_url)
        self.assertIn('per_page=25', next_url)
        self.assertIn('p=2', next_url)
        self.assertNotRegex(next_url, r'(?:[?&])page=')

        second = self.client.get(next_url)
        self.assertEqual(
            second.status_code, 200,
            (next_url, second.get('Location')),
        )
        changelist = second.context['cl']
        self.assertEqual(changelist.result_count, 30)
        self.assertEqual(len(changelist.result_list), 5)
        self.assertTrue(all(
            row.source == 'test'
            and row.is_alive == 1
            and row.category == '新闻'
            for row in changelist.result_list
        ))
        legacy = self.client.get(
            '/admin/web/channel_list/?' + query + '&page=2'
        )
        self.assertEqual(legacy.status_code, 200)
        self.assertEqual(legacy.context['cl'].result_count, 30)
        self.assertEqual(len(legacy.context['cl'].result_list), 5)

    def test_channel_admin_next_page_keeps_filters_with_custom_ignored_params(self):
        for index in range(60):
            matches = index < 30
            Channel.objects.create(
                name=f'分页频道{index + 1:02d}',
                tvg_name=f'分页频道{index + 1:02d}',
                tvg_id=f'paging-{index + 1}',
                sort='测试',
                source='cctv' if matches else 'tvmao',
                channel_id=f'<{"cctv" if matches else "tvmao"}:{index + 1}>',
                ineed=1,
                has_epg=1,
            )
        first = self.client.get(
            '/admin/web/channel/?source__exact=cctv&ineed__exact=1&per_page=25'
        )
        next_match = re.search(
            r'<a href="([^"]+)"[^>]*>下一页</a>'.encode(),
            first.content,
        )
        self.assertIsNotNone(next_match)
        next_url = html.unescape(next_match.group(1).decode())
        self.assertIn('source__exact=cctv', next_url)
        self.assertIn('ineed__exact=1', next_url)
        self.assertIn('p=2', next_url)
        self.assertNotRegex(next_url, r'(?:[?&])page=')

        second = self.client.get(next_url)
        self.assertEqual(second.status_code, 200)
        changelist = second.context['cl']
        self.assertEqual(changelist.result_count, 30)
        self.assertEqual(len(changelist.result_list), 5)
        self.assertTrue(all(
            row.source == 'cctv' and row.ineed == 1
            for row in changelist.result_list
        ))

    def test_custom_console_pages_use_shared_pagination(self):
        for index in range(60):
            ChangeSet.objects.create(
                user=self.admin, title=f'记录{index + 1:02d}', entries=[]
            )
            Task.objects.create(
                kind='xml', status='queued', summary=f'任务{index + 1:02d}'
            )
            CatalogChange.objects.create(
                source='test', kind='added', new_id=str(index + 1),
                new_name=f'来源{index + 1:02d}',
            )
            state = AlertState.objects.create(
                key=f'alert-{index + 1}', active=False
            )
            AlertEvent.objects.create(
                state=state, unique_key=f'event-{index + 1}',
                phase='test', message=f'消息{index + 1:02d}',
            )
            WebAccessLog.objects.create(
                method='GET', path=f'/page/{index + 1}', status=200,
                duration_ms=5,
            )
            Channel_list.objects.create(
                source='test',
                out_channel_id=str(index + 1),
                out_name=f'目录频道{index + 1:02d}',
                normalized_name=f'目录频道{index + 1:02d}',
                inner_channel_id=index + 1,
                is_alive=1,
            )

        urls = (
            '/admin/changes/?per_page=25',
            '/admin/operations/?per_page=25',
            '/admin/catalog-changes/?per_page=25',
            '/admin/notifications/?per_page=25',
            '/admin/access-logs/?per_page=25',
            '/admin/catalog/?per_page=25',
        )
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'data-page-size-select')
                self.assertContains(response, 'selected>25 条')
                self.assertContains(response, '第 1 / 3 页')
                self.assertNotContains(response, 'selected>15 条')

    def test_settings_no_longer_expose_list_per_page(self):
        self.assertNotIn('list_per_page', options())
        response = self.client.get('/admin/settings/')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '后台频道每页条数')

    def test_dashboard_diyp_endpoint_is_clickable(self):
        response = self.client.get('/admin/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<div class="endpoint"><span>DIYP</span><a href="')
        self.assertNotContains(response, '<div class="endpoint"><span>DIYP</span><code>')
        self.assertNotContains(response, '?ch=')
