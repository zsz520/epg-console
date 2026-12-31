from pathlib import Path
import re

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

    def test_theme_contrast_rules_cover_actions_and_public_copy(self):
        admin_css = (
            self.root / 'static' / 'console' / 'admin-lists.css'
        ).read_text(encoding='utf-8')
        design = (
            self.root / 'static' / 'console' / 'design.css'
        ).read_text(encoding='utf-8')
        components = (
            self.root / 'static' / 'console' / 'components.css'
        ).read_text(encoding='utf-8')
        self.assertIn(
            '.epg-admin #changelist .actions .button.primary', admin_css
        )
        self.assertIn('var(--epg-on-accent,#fff)', admin_css)
        self.assertIn('.epg-public p,.epg-public small { color:var(--epg-muted); }', design)
        self.assertIn('.epg-public footer { font-size:var(--epg-font-xs); color:var(--epg-muted); }', design)
        self.assertIn('.epg-public .subscription-link code { color:var(--epg-text); }', design)
        self.assertIn('.category-nav span { font-size:var(--epg-font-xs); color:var(--epg-muted);', components)

    def test_shared_typography_scale_is_loaded_last(self):
        design = (
            self.root / 'static' / 'console' / 'design.css'
        ).read_text(encoding='utf-8')
        typography = (
            self.root / 'static' / 'console' / 'typography.css'
        ).read_text(encoding='utf-8')
        admin_base = (
            self.root / 'templates' / 'admin' / 'base_site.html'
        ).read_text(encoding='utf-8')
        public_base = (
            self.root / 'templates' / 'public' / 'base.html'
        ).read_text(encoding='utf-8')
        self.assertIn('--epg-font-base:13px', design)
        self.assertIn('--epg-font-control-mobile:16px', design)
        self.assertIn('font-size:var(--epg-font-title)', typography)
        self.assertIn('font-size:var(--epg-font-control-mobile)', typography)
        for base in (admin_base, public_base):
            self.assertLess(
                base.index('console/palettes.css'),
                base.index('console/typography.css'),
            )

    def test_public_secondary_search_button_keeps_secondary_contrast(self):
        design = (
            self.root / 'static' / 'console' / 'design.css'
        ).read_text(encoding='utf-8')
        dark = (
            self.root / 'static' / 'console' / 'dark.css'
        ).read_text(encoding='utf-8')
        workbench = (
            self.root / 'static' / 'console' / 'workbench.css'
        ).read_text(encoding='utf-8')
        self.assertIn('.epg-public .search-form button[type=submit]', design)
        self.assertIn(
            'html[data-theme="dark"] .epg-public .search-form button[type=submit]',
            dark,
        )
        self.assertNotIn(
            'html[data-theme="dark"] .epg-public .search-form button {',
            dark,
        )
        self.assertIn(
            '.epg-app.epg-public .search-form .table-density',
            workbench,
        )

    def test_mobile_public_on_air_card_precedes_timeline_with_spacing(self):
        template = (
            self.root / 'templates' / 'public' / 'programme.html'
        ).read_text(encoding='utf-8')
        workbench = (
            self.root / 'static' / 'console' / 'workbench.css'
        ).read_text(encoding='utf-8')
        guide = (
            self.root / 'static' / 'console' / 'public-guide.css'
        ).read_text(encoding='utf-8')
        self.assertIn('href="#on-air-programme"', template)
        self.assertIn('id="on-air-programme"', template)
        self.assertIn(
            '.epg-public .channel-guide-layout { grid-template-columns:'
            'minmax(0,1fr); gap:14px; }',
            workbench,
        )
        self.assertIn(
            '.epg-public .channel-guide-aside { display:contents; }',
            workbench,
        )
        self.assertIn(
            '.epg-public .channel-guide-layout .on-air-card { order:2; }',
            workbench,
        )
        self.assertIn(
            '.epg-public .channel-guide-layout .channel-timeline { order:3; }',
            workbench,
        )
        self.assertIn('.epg-public .on-air-card{display:block', guide)
        self.assertIn(
            '.epg-public .channel-overview{align-items:center}',
            guide,
        )
        self.assertIn(
            '.epg-public .channel-overview { border:0; padding:12px 16px;',
            workbench,
        )
        self.assertIn(
            '.epg-public .site-header nav a { padding:8px 11px; '
            'font-size:var(--epg-font-sm); border-color:var(--epg-border); '
            'background:var(--epg-surface); }',
            workbench,
        )
        self.assertIn(
            '.epg-public footer { padding:20px 32px 30px; text-align:center;',
            workbench,
        )

    def test_mobile_admin_search_and_four_metric_grid_stay_contained(self):
        admin_css = (
            self.root / 'static' / 'console' / 'admin-lists.css'
        ).read_text(encoding='utf-8')
        workbench = (
            self.root / 'static' / 'console' / 'workbench.css'
        ).read_text(encoding='utf-8')
        aliases = (
            self.root / 'templates' / 'console' / 'channel_aliases.html'
        ).read_text(encoding='utf-8')
        self.assertIn('.epg-admin #toolbar.list-search form', admin_css)
        self.assertIn('class="workspace-metrics workspace-metrics-4"', aliases)
        self.assertIn('.workspace-metrics.workspace-metrics-4', workbench)
        self.assertIn('.workspace-metrics>div:last-child:nth-child(odd)', workbench)

    def test_dashboard_metric_values_stay_inside_preview_cards(self):
        dashboard = (
            self.root / 'templates' / 'console' / 'dashboard.html'
        ).read_text(encoding='utf-8')
        workbench = (
            self.root / 'static' / 'console' / 'workbench.css'
        ).read_text(encoding='utf-8')
        typography = (
            self.root / 'static' / 'console' / 'typography.css'
        ).read_text(encoding='utf-8')
        self.assertIn('class="preview-metrics preview-metrics-4"', dashboard)
        self.assertIn('container-name:dashboard-preview', workbench)
        self.assertIn('container-type:inline-size', workbench)
        self.assertIn(
            '.epg-app .preview-metrics.preview-metrics-4 { '
            'grid-template-columns:repeat(2,minmax(0,1fr)); }',
            workbench,
        )
        self.assertIn(
            '@container dashboard-preview (min-width:460px)',
            workbench,
        )
        self.assertIn('overflow-wrap:anywhere', workbench)
        self.assertIn(
            '@container dashboard-preview (max-width:420px)',
            typography,
        )
        quick_actions = dashboard.split(
            '<nav class="dashboard-quick-actions"', 1
        )[1].split('</nav>', 1)[0]
        self.assertNotIn('button primary', quick_actions)
        self.assertEqual(quick_actions.count('button secondary'), 6)

    def test_code_update_actions_use_the_shared_spaced_toolbar(self):
        maintenance = (
            self.root / 'templates' / 'console' / 'maintenance.html'
        ).read_text(encoding='utf-8')
        components = (
            self.root / 'static' / 'console' / 'components.css'
        ).read_text(encoding='utf-8')
        self.assertIn(
            'class="maintenance-actions code-update-actions"', maintenance
        )
        self.assertIn('value="code-apply"', maintenance)
        self.assertIn('value="code-check"', maintenance)
        self.assertIn(
            '.maintenance-actions { display:flex; gap:10px; flex-wrap:wrap;',
            components,
        )

    def test_theme_muted_and_accent_palette_contrast(self):
        palette = (
            self.root / 'static' / 'console' / 'palettes.css'
        ).read_text(encoding='utf-8')

        def color(theme, name):
            for block in re.findall(
                rf'html\[data-theme="{theme}"\]\s*\{{([^}}]+)\}}',
                palette,
            ):
                match = re.search(
                    rf'--epg-{name}:\s*(#[0-9a-fA-F]{{3,6}})', block
                )
                if match:
                    value = match.group(1)
                    if len(value) == 4:
                        value = '#' + ''.join(ch * 2 for ch in value[1:])
                    return value
            raise AssertionError(f'missing palette token {theme}:{name}')

        def luminance(value):
            channels = [
                int(value[index:index + 2], 16) / 255
                for index in (1, 3, 5)
            ]
            linear = [
                channel / 12.92
                if channel <= 0.03928
                else ((channel + 0.055) / 1.055) ** 2.4
                for channel in channels
            ]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(first, second):
            left, right = luminance(first), luminance(second)
            return (max(left, right) + 0.05) / (min(left, right) + 0.05)

        for theme in ('light', 'dark'):
            muted = color(theme, 'muted')
            self.assertGreaterEqual(contrast(muted, color(theme, 'surface')), 4.5)
            self.assertGreaterEqual(contrast(muted, color(theme, 'bg')), 4.5)
            self.assertGreaterEqual(
                contrast(color(theme, 'blue'), color(theme, 'on-accent')),
                4.5,
            )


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
            reverse('admin:web_channel_list_changelist'): '来源目录',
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
