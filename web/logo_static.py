import os
from wsgiref.util import FileWrapper

from whitenoise import WhiteNoise


DEFAULT_CACHE = 'public, max-age=86400, stale-while-revalidate=604800'
SECURITY_HEADERS = (
    ('X-Content-Type-Options', 'nosniff'),
    ('X-Frame-Options', 'DENY'),
    ('Referrer-Policy', 'same-origin'),
    ('Cross-Origin-Opener-Policy', 'same-origin'),
    (
        'Content-Security-Policy',
        "sandbox; default-src 'none'; style-src 'unsafe-inline'",
    ),
)


class LogoWhiteNoise(WhiteNoise):
    """Serve the dynamic local logo directory directly at the WSGI layer."""

    def __init__(self, application, root):
        super().__init__(
            application,
            root=str(root),
            prefix='/logo/',
            autorefresh=True,
            max_age=86400,
            allow_all_origins=False,
            add_headers_function=self._add_headers,
        )

    @staticmethod
    def _add_headers(headers, path, url):
        stat = os.stat(path)
        headers['ETag'] = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'

    def serve(self, static_file, environ, start_response):
        response = static_file.get_response(
            environ.get('REQUEST_METHOD', 'GET'), environ
        )
        headers = [
            (key, value)
            for key, value in response.headers
            if key.lower() != 'cache-control'
        ]
        headers.append(('Cache-Control', DEFAULT_CACHE))
        headers.append(('Accept-Ranges', 'bytes'))
        headers.extend(SECURITY_HEADERS)
        start_response(
            f'{response.status} {response.status.phrase}',
            headers,
        )
        if response.file is not None:
            wrapper = environ.get('wsgi.file_wrapper', FileWrapper)
            return wrapper(response.file)
        return []
