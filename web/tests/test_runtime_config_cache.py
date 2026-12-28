from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from web.models import RuntimeConfig
from web.runtime_config import clear_config_cache, get_config


LOCMEM = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    }
}


@override_settings(CACHES=LOCMEM)
class RuntimeConfigCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        RuntimeConfig.objects.all().delete()
        RuntimeConfig.objects.create(pk=1)

    def tearDown(self):
        cache.clear()

    def test_get_config_caches_and_invalidates_on_save(self):
        with CaptureQueriesContext(connection) as first:
            config = get_config()
        self.assertEqual(len(first), 1)
        with CaptureQueriesContext(connection) as second:
            cached = get_config()
        self.assertEqual(len(second), 0)
        self.assertIsNot(config, cached)
        self.assertEqual(cached.pk, 1)

        config.options = {'site_name': '缓存测试'}
        config.save()
        with CaptureQueriesContext(connection) as third:
            refreshed = get_config()
        self.assertEqual(len(third), 1)
        self.assertEqual(refreshed.options['site_name'], '缓存测试')

    def test_cached_instances_do_not_share_mutable_options(self):
        first = get_config()
        first.options['site_name'] = '未保存'
        second = get_config()
        self.assertNotEqual(second.options.get('site_name'), '未保存')

    def test_clear_cache_refreshes_direct_update(self):
        get_config()
        RuntimeConfig.objects.filter(pk=1).update(options={'site_name': '直接更新'})
        clear_config_cache()
        self.assertEqual(get_config().options['site_name'], '直接更新')
