import os
import shutil
import tempfile
from pathlib import Path
from wsgiref.util import setup_testing_defaults

from django.test import TestCase, override_settings

from web.logo_static import LogoWhiteNoise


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

    def test_logo_is_cached_and_supports_304(self):
        response = self.client.get('/logo/cache-test.png')

        self.assertEqual(response.status_code, 200)
        self.assertIn('max-age=86400', response['Cache-Control'])
        self.assertIn('stale-while-revalidate=604800', response['Cache-Control'])
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertEqual(response['Referrer-Policy'], 'same-origin')
        self.assertEqual(response['Cross-Origin-Opener-Policy'], 'same-origin')
        etag = response['ETag']
        self.assertTrue(etag)
        self.assertTrue(response['Last-Modified'])
        response.close()

        cached = self.client.get(
            '/logo/cache-test.png',
            HTTP_IF_NONE_MATCH=etag,
        )
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.content, b'')

    def test_legacy_version_query_is_ignored_and_file_change_busts_etag(self):
        response = self.client.get('/logo/cache-test.png?v=abc')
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

    def test_missing_logo_returns_404(self):
        response = self.client.get('/logo/missing.png')
        self.assertEqual(response.status_code, 404)

    def test_wsgi_static_logo_serves_dynamic_files_ranges_and_304(self):
        def fallback(environ, start_response):
            start_response('404 Not Found', [('Content-Type', 'text/plain')])
            return [b'fallback']

        app = LogoWhiteNoise(fallback, self.logo_dir)

        def request(path, query='', **headers):
            environ = {}
            setup_testing_defaults(environ)
            environ.update({
                'REQUEST_METHOD': 'GET',
                'PATH_INFO': path,
                'QUERY_STRING': query,
                'wsgi.url_scheme': 'http',
                'SERVER_NAME': 'testserver',
                'SERVER_PORT': '80',
            })
            for key, value in headers.items():
                environ[key] = value
            captured = {}

            def start_response(status, response_headers):
                captured['status'] = status
                captured['headers'] = dict(response_headers)

            result = app(environ, start_response)
            try:
                body = b''.join(result)
            finally:
                close = getattr(result, 'close', None)
                if close:
                    close()
            return captured['status'], captured['headers'], body

        status, headers, body = request('/logo/cache-test.png')
        self.assertEqual(status, '200 OK')
        self.assertEqual(body, self.logo.read_bytes())
        self.assertIn('max-age=86400', headers['Cache-Control'])
        self.assertIn('stale-while-revalidate=604800', headers['Cache-Control'])
        self.assertEqual(headers['Accept-Ranges'], 'bytes')
        self.assertEqual(headers['X-Frame-Options'], 'DENY')
        self.assertNotIn('Access-Control-Allow-Origin', headers)

        status, headers, body = request(
            '/logo/cache-test.png',
            HTTP_IF_NONE_MATCH=headers['ETag'],
        )
        self.assertEqual(status, '304 Not Modified')
        self.assertEqual(body, b'')

        status, headers, body = request(
            '/logo/cache-test.png',
            HTTP_RANGE='bytes=0-3',
        )
        self.assertEqual(status, '206 Partial Content')
        self.assertEqual(body, b'\x89PNG')
        self.assertTrue(headers['Content-Range'].startswith('bytes 0-3/'))

        dynamic = self.logo_dir / 'dynamic.png'
        dynamic.write_bytes(b'\x89PNG\r\n\x1a\ndynamic')
        status, headers, body = request('/logo/dynamic.png')
        self.assertEqual(status, '200 OK')
        self.assertEqual(body, dynamic.read_bytes())

        status, headers, body = request('/not-a-logo')
        self.assertEqual(status, '404 Not Found')
        self.assertEqual(body, b'fallback')
