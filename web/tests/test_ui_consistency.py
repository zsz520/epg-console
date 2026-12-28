from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from web.models import Channel, Channel_list, Crawl_log, Epg, Task, XmltvFeed

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


class UiConsistencyTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[2]

    def test_shared_confirmation_dialog_replaces_native_confirm(self):
        interface = (self.root / 'static' / 'console' / 'interface.js').read_text(
            encoding='utf-8'
        )
        logo_js = (self.root / 'static' / 'console' / 'logo-management.js').read_text(
            encoding='utf-8'
        )
        maintenance = (
            self.root / 'templates' / 'console' / 'maintenance.html'
        ).read_text(encoding='utf-8')
        logos = (
            self.root / 'templates' / 'console' / 'logos.html'
        ).read_text(encoding='utf-8')
        self.assertIn('window.epgConfirm', interface)
        self.assertIn('form.dataset.confirm', interface)
        self.assertNotIn('window.confirm', logo_js)
        self.assertNotIn('confirm(', maintenance)
        self.assertIn('data-confirm="确认更新到', maintenance)
        self.assertIn('data-confirm="删除这个频道名与台标的映射？"', logos)

    def test_category_dialog_keeps_header_and_footer_visible(self):
        css = (
            self.root / 'static' / 'console' / 'choice-select.css'
        ).read_text(encoding='utf-8')
        self.assertIn('.category-dialog[open]', css)
        self.assertIn('flex-direction:column', css)
        self.assertIn('overflow-y:auto', css)

    def test_xmltv_page_uses_unified_heading(self):
        template = (
            self.root / 'templates' / 'admin' / 'web' / 'xmltvfeed'
            / 'change_list.html'
        ).read_text(encoding='utf-8')
        base = (
            self.root / 'templates' / 'admin' / 'change_list.html'
        ).read_text(encoding='utf-8')
        self.assertIn('{% block content_title %}{% endblock %}', base)
        self.assertIn('{% block list_title %}XML 来源{% endblock %}', template)

    def test_admin_list_action_bar_is_modern_and_keeps_django_hooks(self):
        actions = (
            self.root / 'templates' / 'admin' / 'actions.html'
        ).read_text(encoding='utf-8')
        css = (
            self.root / 'static' / 'console' / 'admin-lists.css'
        ).read_text(encoding='utf-8')
        self.assertIn('class="actions workspace-toolbar workspace-batch epg-actions"', actions)
        self.assertIn('选择操作…', actions)
        self.assertNotIn('---------', actions)
        self.assertIn('class="action-counter"', actions)
        self.assertIn('class="button primary epg-action-run"', actions)
        self.assertIn('field.is_hidden', actions)
        self.assertIn('.list-control-bar .actions', css)
        self.assertIn('.epg-filter-group', css)

    def test_admin_search_filter_and_object_tools_use_shared_markup(self):
        search = (
            self.root / 'templates' / 'admin' / 'search_form.html'
        ).read_text(encoding='utf-8')
        filters = (
            self.root / 'templates' / 'admin' / 'filter.html'
        ).read_text(encoding='utf-8')
        tools = (
            self.root / 'templates' / 'admin' / 'change_list_object_tools.html'
        ).read_text(encoding='utf-8')
        self.assertIn('class="list-search-field"', search)
        self.assertIn("name='search'", search)
        self.assertIn('class="epg-filter-group"', filters)
        self.assertNotIn('By ', filters)
        self.assertIn('>新增</a>', tools)
        self.assertNotIn('Add ', tools)


@override_settings(STORAGES=STATIC)
class AdminListPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            'admin-list-ui', password='test'
        )
        self.client.force_login(self.user)
        self.channel = Channel.objects.create(
            name='页面测试频道', tvg_name='ui-test', tvg_id='ui-test',
            sort='测试', source='cctv', channel_id='<cctv:cctv1>',
            ineed=1, has_epg=1,
        )
        Channel_list.objects.create(
            out_channel_id='cctv1', out_name='页面测试来源',
            normalized_name='页面测试来源', source='cctv',
        )
        XmltvFeed.objects.create(
            name='页面测试 XML', url='https://example.test/epg.xml'
        )
        Epg.objects.create(
            channel_id=str(self.channel.pk), program_date='2026-12-28',
            starttime='2026-12-28T00:00:00+08:00',
            endtime='2026-12-28T01:00:00+08:00',
            title='页面测试节目', source='cctv',
        )
        Crawl_log.objects.create(msg='页面测试日志', level=1)
        Task.objects.create(kind='xml')

    def test_all_native_admin_lists_use_the_shared_modern_shell(self):
        cases = {
            reverse('admin:web_channel_changelist'): '频道列表',
            reverse('admin:web_channel_list_changelist'): '频道来源整理表',
            reverse('admin:web_xmltvfeed_changelist'): 'XML 来源',
            reverse('admin:web_epg_changelist'): '节目列表',
            reverse('admin:web_crawl_log_changelist'): '抓取日志',
            reverse('admin:web_task_changelist'): '后台任务',
            reverse('admin:web_apiaccesskey_changelist'): '接口密钥',
            reverse('admin:auth_user_changelist'): '用户管理',
            reverse('admin:auth_group_changelist'): '权限分组',
        }
        for url, heading in cases.items():
            with self.subTest(url=url):
                response = self.client.get(url)
                html = response.content.decode()
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'console/admin-lists.css')
                self.assertContains(response, 'class="hero compact list-hero"')
                self.assertContains(response, f'<h1>{heading}</h1>', html=True)
                self.assertNotIn('---------', html)

    def test_bulk_action_pages_use_the_modern_toolbar(self):
        for url in (
            reverse('admin:web_channel_changelist'),
            reverse('admin:web_channel_list_changelist'),
            reverse('admin:web_xmltvfeed_changelist'),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'epg-action-select')
                self.assertContains(response, '选择操作…')
                self.assertContains(response, 'epg-actions-selection')
                self.assertContains(response, 'list-control-bar-top')
                self.assertContains(response, 'management-pagination')

    def test_channel_and_xmltv_lists_keep_order_controls_in_the_shared_shell(self):
        for url in (
            reverse('admin:web_channel_changelist'),
            reverse('admin:web_xmltvfeed_changelist'),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, 'list-guide-panel')
                self.assertContains(response, 'channel-order-toolbar')
