import os
from pathlib import Path
import socket
import tempfile
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from web.models import XmltvFeed
from web.url_policy import UnsafeURL, validate_fetch_url


def resolver(address):
    return lambda host, port, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port)),
    ]


class OutboundNetworkPolicyTests(SimpleTestCase):
    def test_private_loopback_link_local_and_reserved_targets_are_blocked(self):
        for address in (
            '127.0.0.1',
            '10.0.0.8',
            '169.254.169.254',
            '192.168.1.10',
            '100.64.0.1',
            '0.0.0.0',
            '::1',
            'fd00::1',
            'fe80::1',
            '::ffff:127.0.0.1',
        ):
            with self.subTest(address=address), self.assertRaises(UnsafeURL):
                validate_fetch_url(
                    f'http://[{address}]/' if ':' in address
                    else f'http://{address}/',
                    resolver=resolver(address),
                )

    def test_public_target_is_allowed_and_https_can_be_required(self):
        validate_fetch_url(
            'https://epg.example.test/feed.xml',
            resolver=resolver('93.184.216.34'),
        )
        with self.assertRaises(UnsafeURL):
            validate_fetch_url(
                'http://epg.example.test/feed.xml',
                https_only=True,
                resolver=resolver('93.184.216.34'),
            )

    def test_dns_answer_mixing_public_and_private_addresses_is_rejected(self):
        mixed = lambda host, port, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.2', port)),
        ]
        with self.assertRaises(UnsafeURL):
            validate_fetch_url('https://epg.example.test/', resolver=mixed)

    def test_private_target_requires_explicit_host_or_cidr_allowlist(self):
        with patch.dict(os.environ, {
            'EPG_ALLOW_PRIVATE_FETCH_HOSTS': 'notify.local',
        }):
            validate_fetch_url(
                'http://notify.local/hook',
                resolver=resolver('192.168.1.20'),
            )
        with patch.dict(os.environ, {
            'EPG_ALLOW_PRIVATE_FETCH_HOSTS': '192.168.1.0/24',
        }):
            validate_fetch_url(
                'http://192.168.1.20/hook',
                resolver=resolver('192.168.1.20'),
            )

    def test_credentials_and_fragments_are_rejected(self):
        for value in (
            'https://user:pass@epg.example.test/feed.xml',
            'https://epg.example.test/feed.xml#fragment',
        ):
            with self.subTest(value=value), self.assertRaises(UnsafeURL):
                validate_fetch_url(
                    value, resolver=resolver('93.184.216.34'),
                )

    def test_logo_store_blocks_private_address_without_making_request(self):
        from web import logos

        with tempfile.TemporaryDirectory() as folder:
            with override_settings(DATA_DIR=folder), patch(
                'requests.Session.get'
            ) as request:
                with self.assertRaises(UnsafeURL):
                    logos.store(
                        'http://127.0.0.1/logo.png', 'https://epg.example.test',
                    )
                request.assert_not_called()


class XmltvSecurityValidationTests(SimpleTestCase):
    def test_xmltv_feed_rejects_credentials_and_insecure_mirrors(self):
        bad_url = XmltvFeed(
            name='bad-url',
            url='https://user:pass@epg.example.test/feed.xml',
        )
        with self.assertRaises(ValidationError):
            bad_url.full_clean()
        insecure_mirror = XmltvFeed(
            name='bad-mirror',
            url='https://epg.example.test/feed.xml',
            github_accelerators='http://ghfast.top/https://example.test/feed.xml',
        )
        with self.assertRaises(ValidationError):
            insecure_mirror.full_clean()


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
})
class AdminSecurityTests(TestCase):
    def test_login_is_rate_limited(self):
        client = Client()
        with patch('web.rate_limit.consume', return_value=(False, 30)):
            response = client.post(
                reverse('admin:login'),
                {'username': 'admin', 'password': 'wrong'},
            )
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response['Retry-After'], '30')
        self.assertEqual(response['Cache-Control'], 'no-store')

    def test_security_headers_are_sent(self):
        response = Client().get('/web/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response['X-Frame-Options'], 'DENY')
        self.assertEqual(
            response['Referrer-Policy'], 'strict-origin-when-cross-origin',
        )

    def test_default_admin_password_is_random(self):
        source = (
            Path(__file__).resolve().parents[2]
            / 'docker' / 'entrypoint.py'
        ).read_text(encoding='utf-8')
        self.assertIn('secrets.token_urlsafe(18)', source)
        self.assertNotIn("or 'admin'", source)
