from django.test import RequestFactory, TestCase

from web.categories import navigation
from web.models import Channel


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
        public = navigation(factory.get('/'))
        admin = navigation(factory.get('/admin/web/channel/'))
        self.assertEqual(
            [item['label'] for item in public['display_categories']],
            [item['label'] for item in admin['display_categories']],
        )
