from pathlib import Path

from django.test import SimpleTestCase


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
        self.assertIn('{% block content_title %}{% endblock %}', template)
        self.assertIn('<h1>XML 来源</h1>', template)
