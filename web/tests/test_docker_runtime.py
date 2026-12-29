import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import yaml
from django.test import RequestFactory, SimpleTestCase

from docker import supervisor, web_runtime
from web.network import client_ip


class ContainerRuntimeTests(SimpleTestCase):
    def test_prepare_runtime_creates_all_nginx_work_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'nginx'
            repo = Path(__file__).resolve().parents[2]
            with patch.dict(os.environ, {'EPG_CODE_ROOT': str(repo)}):
                web_runtime.prepare_runtime(root)
            for name in ('', 'client_body', 'proxy', 'fastcgi', 'uwsgi', 'scgi'):
                self.assertTrue((root / name).is_dir(), name)
            self.assertTrue((root / 'nginx.conf').is_file())

    def test_web_commands_use_private_backend_and_public_nginx(self):
        with patch('docker.web_runtime.available_cpu_count', return_value=2), \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop('EPG_WEB_WORKERS', None)
            os.environ.pop('EPG_WEB_THREADS', None)
            commands = web_runtime.web_commands()
        backend, frontend = commands
        self.assertIn('unix:/tmp/epg-nginx/gunicorn.sock', backend)
        self.assertNotIn('0.0.0.0:8000', backend)
        self.assertEqual(backend[backend.index('--workers') + 1], '5')
        self.assertEqual(backend[backend.index('--threads') + 1], '4')
        self.assertEqual(frontend[0], '/usr/sbin/nginx')
        self.assertIn('/tmp/epg-nginx/nginx.conf', frontend)
        self.assertEqual(frontend[-1], 'daemon off;')

    def test_web_process_counts_are_bounded_and_configurable(self):
        with patch('docker.web_runtime.available_cpu_count', return_value=3), \
                patch.dict(os.environ, {}, clear=False):
            os.environ.pop('EPG_WEB_WORKERS', None)
            os.environ.pop('EPG_WEB_THREADS', None)
            self.assertEqual(web_runtime.web_process_counts(), (7, 4))
        with patch.dict(os.environ, {
            'EPG_WEB_WORKERS': '4',
            'EPG_WEB_THREADS': '3',
        }):
            self.assertEqual(web_runtime.web_process_counts(), (4, 3))
        with patch.dict(os.environ, {
            'EPG_WEB_WORKERS': '999',
            'EPG_WEB_THREADS': 'bad',
        }):
            self.assertEqual(
                web_runtime.web_process_counts(),
                (web_runtime.MAX_WORKERS, 4),
            )

    def test_cpu_quota_rounds_fractional_cores_up(self):
        self.assertEqual(web_runtime._quota_cores(200000, 100000), 2)
        self.assertEqual(web_runtime._quota_cores(150000, 100000), 2)
        self.assertIsNone(web_runtime._quota_cores(-1, 100000))

    def test_persistent_static_files_require_a_code_update_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code = root / 'app'
            static = root / 'data' / 'staticfiles'
            code.mkdir()
            static.mkdir(parents=True)
            (static / 'staticfiles.json').write_text('{}', encoding='utf-8')
            self.assertIsNone(web_runtime.persistent_static_root(root / 'data', code))
            (code / '.code-update.json').write_text('{}', encoding='utf-8')
            self.assertEqual(
                web_runtime.persistent_static_root(root / 'data', code),
                static,
            )
            (static / 'staticfiles.json').unlink()
            self.assertIsNone(web_runtime.persistent_static_root(root / 'data', code))

    def test_container_keeps_ipv6_network_and_listener(self):
        repo = Path(__file__).resolve().parents[2]
        nginx = (repo / 'docker' / 'nginx.conf').read_text(encoding='utf-8')
        self.assertIn('listen [::]:8000', nginx)
        compose = yaml.safe_load(
            (repo / 'compose.yaml').read_text(encoding='utf-8')
        )
        network = compose['networks']['default']
        self.assertTrue(network['enable_ipv6'])
        self.assertIn(
            'fd57:6570:6720::/64',
            [item['subnet'] for item in network['ipam']['config']],
        )

    def test_container_supervisor_monitors_gunicorn_nginx_and_scheduler(self):
        with patch('docker.supervisor.supervise', return_value=0) as supervise:
            supervisor.main(web_runtime.web_commands())
        commands = supervise.call_args.args[0]
        self.assertEqual(len(commands), 3)
        self.assertEqual(commands[0][0], 'gunicorn')
        self.assertEqual(commands[1][0], '/usr/sbin/nginx')
        self.assertEqual(commands[2][1:], ['docker/entrypoint.py', 'scheduler'])


class ClientAddressTests(SimpleTestCase):
    def request(self, remote, real_ip=None):
        extra = {'REMOTE_ADDR': remote}
        if real_ip is not None:
            extra['HTTP_X_REAL_IP'] = real_ip
        return RequestFactory().get('/', **extra)

    def test_forwarded_address_is_ignored_without_trusted_proxy(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('EPG_TRUSTED_PROXY', None)
            self.assertEqual(client_ip(self.request('203.0.113.10', '198.51.100.20')), '203.0.113.10')

    def test_nginx_can_supply_the_real_address(self):
        with patch.dict(os.environ, {'EPG_TRUSTED_PROXY': '127.0.0.1'}):
            self.assertEqual(client_ip(self.request('127.0.0.1', '2001:db8::5')), '2001:db8::5')
            self.assertEqual(client_ip(self.request('203.0.113.10', '198.51.100.20')), '203.0.113.10')

    def test_unix_socket_can_trust_nginx_real_address(self):
        with patch.dict(os.environ, {'EPG_TRUSTED_PROXY': 'unix'}):
            self.assertEqual(client_ip(self.request('', '198.51.100.20')), '198.51.100.20')

    def test_invalid_forwarded_address_falls_back_to_direct_address(self):
        with patch.dict(os.environ, {'EPG_TRUSTED_PROXY': '127.0.0.1'}):
            self.assertEqual(client_ip(self.request('127.0.0.1', 'not-an-ip')), '127.0.0.1')
