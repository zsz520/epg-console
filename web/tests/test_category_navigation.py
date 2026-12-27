from django.test import RequestFactory, TestCase

from web.categories import navigation
from web.models import Channel, RuntimeConfig


class CategoryNavigationTests(TestCase):
    def setUp(self):
        for index, category in enumerate(('央视', '卫视', '数字付费', '广东')):
            Channel.objects.create(
                name=f'分类测试{index}', tvg_name=f'category-test-{index}',
                tvg_id=f'category-test-{index}', sort=category, source='cctv',
                channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
            )

    def test_admin_uses_the_same_flat_category_items_as_public_navigation(self):
        request = RequestFactory().get('/admin/web/channel/')
        context = navigation(request)
        labels = [item['label'] for item in context['display_categories']]
        self.assertEqual(labels[:4], ['央视', '卫视', '数字付费', '广东'])
        self.assertTrue(all('sort__exact=' in item['url'] for item in context['display_categories']))
        self.assertNotIn('region-menu', ''.join(labels))

    def test_public_and_admin_have_the_same_category_order(self):
        factory = RequestFactory()
        public = navigation(factory.get('/web/'))
        admin = navigation(factory.get('/admin/web/channel/'))
        self.assertEqual(
            [item['label'] for item in public['display_categories']],
            [item['label'] for item in admin['display_categories']],
        )

    def test_custom_order_is_shared_and_does_not_add_missing_groups(self):
        RuntimeConfig.objects.update_or_create(pk=1, defaults={
            'options': {'category_navigation_order': ['不存在', '广东', '卫视']},
        })
        for route in ('/web/', '/admin/web/channel/'):
            context = navigation(RequestFactory().get(route))
            self.assertEqual([item['label'] for item in context['display_categories']],
                             ['广东', '卫视', '央视', '数字付费'])

    def test_new_and_multi_category_groups_are_appended_without_hiding_channels(self):
        RuntimeConfig.objects.update_or_create(pk=1, defaults={
            'options': {'category_navigation_order': ['广东', '卫视']},
        })
        Channel.objects.create(name='新增分组频道', tvg_id='new-group', source='cctv',
                               channel_id='<cctv:cctv1>', sort='重庆|湖南', ineed=1, has_epg=1)
        context = navigation(RequestFactory().get('/web/'))
        labels = [item['label'] for item in context['public_categories']]
        self.assertEqual(labels[:2], ['广东', '卫视'])
        self.assertIn('重庆', labels)
        self.assertIn('湖南', labels)
        self.assertEqual(context['all_channel_count'], 5)

    def test_navigation_order_does_not_reorder_channels(self):
        from web.ordering import ordered_channels
        before = list(ordered_channels(Channel.objects.all()).values_list('pk', flat=True))
        RuntimeConfig.objects.update_or_create(pk=1, defaults={
            'options': {'category_navigation_order': ['广东', '数字付费', '卫视', '央视']},
        })
        navigation(RequestFactory().get('/web/'))
        self.assertEqual(before, list(ordered_channels(Channel.objects.all()).values_list('pk', flat=True)))

    def test_order_respects_hidden_empty_and_disabled_categories(self):
        Channel.objects.filter(sort='卫视').update(ineed=0)
        RuntimeConfig.objects.update_or_create(pk=1, defaults={'options': {
            'category_navigation_order': ['卫视', '不存在', '广东'],
            'public_show_empty_categories': False,
        }})
        public = navigation(RequestFactory().get('/web/'))
        admin = navigation(RequestFactory().get('/admin/web/channel/'))
        self.assertEqual(public['display_categories'][0]['label'], '广东')
        self.assertNotIn('卫视', [item['label'] for item in public['display_categories']])
        self.assertEqual(admin['display_categories'][0]['label'], '卫视')


class CategoryOrderSettingsTests(TestCase):
    def setUp(self):
        from web.runtime_config import get_config
        self.config = get_config()

    def form(self, **data):
        from web.settings_form import SettingsForm
        return SettingsForm(data={
            'task_timeout_seconds': self.config.task_timeout_seconds,
            'source_timeout_seconds': self.config.source_timeout_seconds,
            **data,
        }, instance=self.config)

    def test_save_persists_json_order_and_blank_restores_default(self):
        form = self.form(category_navigation_order=' 广东 \r\n\r\n卫视\n央视 ')
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.config.refresh_from_db()
        self.assertEqual(self.config.options['category_navigation_order'], ['广东', '卫视', '央视'])
        reset = self.form(category_navigation_order='')
        self.assertTrue(reset.is_valid(), reset.errors)
        reset.save()
        self.config.refresh_from_db()
        self.assertEqual(self.config.options['category_navigation_order'], [])

    def test_old_form_omitting_new_field_preserves_saved_order(self):
        self.config.options = {'category_navigation_order': ['广东', '央视']}
        self.config.save()
        for data in ({}, {'_settings_full': '1', '_settings_version': '8'}):
            form = self.form(**data)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data['category_navigation_order'], ['广东', '央视'])

    def test_duplicate_or_invalid_names_report_the_line(self):
        for value in ('广东\n广东', '央视\n卫视|广东', '央视\n' + '长' * 51):
            form = self.form(category_navigation_order=value)
            self.assertFalse(form.is_valid())
            self.assertIn('第 2 行', str(form.errors['category_navigation_order']))

    def test_widget_escapes_category_names_and_keeps_textarea_fallback(self):
        from web.category_order import CategoryOrderField, CategoryOrderWidget
        field = CategoryOrderField(required=False, widget=CategoryOrderWidget(['<script>alert(1)</script>']))
        from django import forms
        class PreviewForm(forms.Form):
            order = field
        html = str(PreviewForm(initial={'order': ['广东', '央视']})['order'])
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('<textarea', html)
        self.assertIn('广东\n央视', html)

    def test_guest_source_switch_and_old_form_compatibility(self):
        self.config.options = {'public_show_source': True}
        self.config.save()
        old = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(old.is_valid(), old.errors)
        self.assertTrue(old.cleaned_data['public_show_source'])
        unchecked = self.form(_settings_full='1', _settings_version='8', _public_source_version='1')
        self.assertTrue(unchecked.is_valid(), unchecked.errors)
        self.assertFalse(unchecked.cleaned_data['public_show_source'])
        checked = self.form(_public_source_version='1', public_show_source='on')
        self.assertTrue(checked.is_valid(), checked.errors)
        self.assertTrue(checked.cleaned_data['public_show_source'])


class ChannelCategoryOrderTests(TestCase):
    def setUp(self):
        Channel.objects.create(
            name='分类顺序测试', tvg_name='category-order-test',
            tvg_id='category-order-test', sort='宁夏|卫视', source='cctv',
            channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        )

    def test_widget_keeps_saved_selected_order_before_other_options(self):
        from web.forms import GroupInput
        context = GroupInput().get_context('sort', '宁夏|卫视', {'id': 'id_sort'})
        self.assertEqual(
            [group['name'] for group in context['groups'][:2]],
            ['宁夏', '卫视'],
        )
        self.assertTrue(all(group['selected'] for group in context['groups'][:2]))
        self.assertEqual(context['selected_labels'], '宁夏、卫视')

    def test_submitted_list_order_is_serialized_without_sorting(self):
        from django.http import QueryDict
        from web.forms import CategoryField, GroupInput
        data = QueryDict(mutable=True)
        data.setlist('sort', ['宁夏', '卫视'])
        value = GroupInput().value_from_datadict(data, {}, 'sort')
        self.assertEqual(value, ['宁夏', '卫视'])
        self.assertEqual(CategoryField().to_python(value), '宁夏|卫视')

    def test_rendered_widget_contains_order_editor_and_selected_first(self):
        from django import forms
        from web.forms import CategoryField, GroupInput
        class PreviewForm(forms.Form):
            sort = CategoryField(widget=GroupInput)
        html = str(PreviewForm(initial={'sort': '宁夏|卫视'})['sort'])
        self.assertIn('category-tag-order', html)
        self.assertIn('标签顺序', html)
        self.assertLess(html.index('value="宁夏"'), html.index('value="卫视"'))

    def test_bulk_group_form_preserves_posted_order(self):
        from web.channel_groups import GroupForm
        form = GroupForm(data={
            'mode': 'replace',
            'sort': ['宁夏', '卫视'],
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['sort'], '宁夏|卫视')
