import os
import shutil
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings


class LogoCacheTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='logo-cache-'))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.data, True)
        self.logo_dir = self.data / 'logo'
        self.logo_dir.mkdir()
        self.logo = self.logo_dir / 'cache-test.png'
        self.logo.write_bytes(b'\x89PNG\r\n\x1a\ncache')
        os.utime(self.logo, (1760000000, 1760000000))

    def test_versioned_logo_is_long_cached_and_supports_304(self):
        response = self.client.get('/logo/cache-test.png?v=abc')

        self.assertEqual(response.status_code, 200)
        self.assertIn('max-age=31536000', response['Cache-Control'])
        self.assertIn('immutable', response['Cache-Control'])
        etag = response['ETag']
        self.assertTrue(etag)
        self.assertTrue(response['Last-Modified'])
        response.close()

        cached = self.client.get(
            '/logo/cache-test.png?v=abc',
            HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.content, b'')

    def test_unversioned_logo_uses_etag_and_last_modified(self):
        response = self.client.get('/logo/cache-test.png')
        self.assertEqual(response.status_code, 200)
        self.assertIn('max-age=86400', response['Cache-Control'])
        self.assertIn('stale-while-revalidate=604800', response['Cache-Control'])
        etag = response['ETag']
        last_modified = response['Last-Modified']
        response.close()

        by_etag = self.client.get(
            '/logo/cache-test.png', HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(by_etag.status_code, 304)
        by_time = self.client.get(
            '/logo/cache-test.png', HTTP_IF_MODIFIED_SINCE=last_modified,
        )
        self.assertEqual(by_time.status_code, 304)

        self.logo.write_bytes(b'\x89PNG\r\n\x1a\nchanged')
        os.utime(self.logo, (1760000100, 1760000100))
        changed = self.client.get(
            '/logo/cache-test.png', HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed['ETag'], etag)
