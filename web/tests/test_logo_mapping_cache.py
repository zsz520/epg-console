from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from web.logo_cache import (
    clear_logo_mapping_cache,
    fuzzy_rows,
    mapping_logo,
)
from web.models import LogoMapping


LOCMEM = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    }
}


@override_settings(CACHES=LOCMEM)
class LogoMappingCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.mapping = LogoMapping.objects.create(
            channel_name='缓存测试台',
            logo_url='https://example.test/one.png',
        )

    def tearDown(self):
        cache.clear()

    def test_mapping_logo_caches_and_invalidates_on_save_and_delete(self):
        with CaptureQueriesContext(connection) as first:
            self.assertEqual(
                mapping_logo('缓存测试台'),
                'https://example.test/one.png',
            )
        self.assertEqual(len(first), 1)
        with CaptureQueriesContext(connection) as second:
            self.assertEqual(
                mapping_logo('缓存测试台'),
                'https://example.test/one.png',
            )
        self.assertEqual(len(second), 0)

        self.mapping.logo_url = 'https://example.test/two.png'
        self.mapping.save()
        with CaptureQueriesContext(connection) as third:
            self.assertEqual(
                mapping_logo('缓存测试台'),
                'https://example.test/two.png',
            )
        self.assertEqual(len(third), 1)

        self.mapping.delete()
        self.assertEqual(mapping_logo('缓存测试台'), '')

    def test_fuzzy_rows_uses_cache(self):
        with CaptureQueriesContext(connection) as first:
            rows = fuzzy_rows()
        self.assertEqual(len(first), 1)
        self.assertEqual(rows[0].channel_name, '缓存测试台')
        with CaptureQueriesContext(connection) as second:
            rows = fuzzy_rows()
        self.assertEqual(len(second), 0)
        self.assertEqual(rows[0].logo_url, 'https://example.test/one.png')

    def test_clear_cache_refreshes_direct_update(self):
        mapping_logo('缓存测试台')
        LogoMapping.objects.filter(pk=self.mapping.pk).update(
            logo_url='https://example.test/direct.png',
        )
        clear_logo_mapping_cache()
        self.assertEqual(
            mapping_logo('缓存测试台'),
            'https://example.test/direct.png',
        )
