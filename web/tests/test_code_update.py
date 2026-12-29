import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from web import code_update
from web.runtime_config import get_config


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


def add_file(archive, name, body):
    info = tarfile.TarInfo(name)
    data = body.encode('utf-8')
    info.size = len(data)
    info.mode = 0o644
    archive.addfile(info, io.BytesIO(data))


class CodeUpdateUnitTests(TestCase):
    def test_settings_validate_accelerators(self):
        from web.settings_form import SettingsForm
        config = get_config()
        config.options = {}
        config.save()
        with patch.dict(os.environ, {
            'EPG_CODE_UPDATE_ACCELERATOR_HOSTS': 'ghfast.top,proxy.example',
        }):
            form = SettingsForm(
                {
                    'task_timeout_seconds': 3600,
                    'source_timeout_seconds': 120,
                    '_code_update_version': '1',
                    'code_update_github_accelerators':
                        'https://ghfast.top/\nhttps://proxy.example/{url}',
                },
                instance=config,
            )
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(
                form.cleaned_data['code_update_github_accelerators'],
                ['https://ghfast.top/{url}', 'https://proxy.example/{url}'],
            )
        bad = SettingsForm(
            {
                'task_timeout_seconds': 3600,
                'source_timeout_seconds': 120,
                '_code_update_version': '1',
                'code_update_github_accelerators':
                    'https://user:password@proxy.example/',
            },
            instance=config,
        )
        self.assertFalse(bad.is_valid())
        self.assertIn('code_update_github_accelerators', bad.errors)

    def test_runtime_nginx_uses_persistent_static_root(self):
        from docker.web_runtime import prepare_runtime
        repo = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            static = Path(folder) / 'staticfiles'
            runtime = Path(folder) / 'nginx'
            with patch.dict(os.environ, {
                'EPG_CODE_ROOT': str(repo),
                'EPG_STATIC_ROOT': str(static),
            }):
                prepare_runtime(runtime)
            config = (runtime / 'nginx.conf').read_text(encoding='utf-8')
            self.assertIn(f'alias {static}/;', config)

    def test_accelerator_prefixes_and_templates(self):
        url = 'https://github.com/zsz520/epg-console/archive/main.tar.gz'
        with patch.dict(os.environ, {
            'EPG_CODE_UPDATE_ACCELERATOR_HOSTS': 'ghfast.top,proxy.example',
        }):
            self.assertEqual(
                code_update.accelerated_urls(url, [
                    'https://ghfast.top/',
                    'https://proxy.example/{url}',
                ]),
                [
                    url,
                    'https://ghfast.top/' + url,
                    'https://proxy.example/' + url,
                ],
            )
        with self.assertRaises(code_update.CodeUpdateError):
            code_update.normalize_accelerators(
                ['https://user:password@proxy.example/']
            )

    def test_accelerator_requires_https_and_allowlisted_host(self):
        with self.assertRaises(code_update.CodeUpdateError):
            code_update.normalize_accelerators(['http://ghfast.top/'])
        with self.assertRaises(code_update.CodeUpdateError):
            code_update.normalize_accelerators(['https://evil.example/{url}'])

    def test_version_comparison(self):
        self.assertEqual(
            code_update.compare_versions('26.12.28r171', '26.12.28r172'),
            'newer_available',
        )
        self.assertEqual(
            code_update.compare_versions('26.12.28r172', '26.12.28r172'),
            'same',
        )
        self.assertEqual(
            code_update.compare_versions('26.12.28r173', '26.12.28r172'),
            'current_newer',
        )

    def test_extract_archive_rejects_traversal_and_links(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bad = root / 'bad.tar.gz'
            with tarfile.open(bad, 'w:gz') as archive:
                add_file(archive, '../escape', 'bad')
            with self.assertRaises(code_update.CodeUpdateError):
                code_update.extract_archive(bad, root / 'bad-out')

            linked = root / 'linked.tar.gz'
            with tarfile.open(linked, 'w:gz') as archive:
                info = tarfile.TarInfo('repo-main/link')
                info.type = tarfile.SYMTYPE
                info.linkname = '../outside'
                archive.addfile(info)
            with self.assertRaises(code_update.CodeUpdateError):
                code_update.extract_archive(linked, root / 'link-out')

    def test_extract_archive_strips_top_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive_path = root / 'good.tar.gz'
            with tarfile.open(archive_path, 'w:gz') as archive:
                add_file(archive, 'repo-main/VERSION', '26.12.28r172\n')
                add_file(archive, 'repo-main/manage.py', 'print(1)\n')
            extracted = code_update.extract_archive(
                archive_path, root / 'out',
            )
            self.assertEqual(extracted.name, 'repo-main')
            self.assertEqual(
                (extracted / 'VERSION').read_text(encoding='utf-8').strip(),
                '26.12.28r172',
            )

    def test_check_latest_caches_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'app'
            data = Path(folder) / 'data'
            root.mkdir()
            (root / 'VERSION').write_text('26.12.28r171\n')
            latest = {
                'repository': 'zsz520/epg-console',
                'branch': 'main',
                'mode': 'commit',
                'commit': 'a' * 40,
                'version': '26.12.28r172',
                'message': 'test update',
                'published_at': None,
                'requires_image': False,
                'archive_urls': [],
            }
            with patch.object(
                code_update, 'latest_commit', return_value=latest,
            ) as fetch:
                first = code_update.check_latest(
                    force=True, root=root, directory=data, accelerators=[],
                )
                second = code_update.check_latest(
                    root=root, directory=data, accelerators=[],
                )
            self.assertTrue(first['update_available'])
            self.assertFalse(first['cached'])
            self.assertTrue(second['cached'])
            self.assertEqual(fetch.call_count, 1)

    def test_apply_update_installs_code_and_swaps_static_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'app'
            data = Path(folder) / 'data'
            stage = Path(folder) / 'stage'
            root.mkdir()
            (data / 'code-updates' / 'archives').mkdir(parents=True)
            (data / 'staticfiles').mkdir(parents=True)
            (data / 'staticfiles' / 'staticfiles.json').write_text('{}')
            stage.mkdir()
            sensitive = {
                'Dockerfile': 'FROM python:3.14-slim\n',
                'requirements.txt': 'Django>=5.2,<5.3\n',
                'docker/requirements.lock': 'Django==5.2\n',
            }
            for relative, body in {
                'VERSION': '26.12.28r171\n',
                'manage.py': 'print(1)\n',
                'epg/settings.py': 'DEBUG = False\n',
                'epg/wsgi.py': 'application = None\n',
                'docker/entrypoint.py': 'print(1)\n',
                'docker/nginx.conf': 'server {}\n',
                'web/keep.py': 'old\n',
                'web/old.py': 'old\n',
                **sensitive,
            }.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding='utf-8')
            (root / '.code-update-files.json').write_text(
                '{"files":["web/keep.py","web/old.py"]}',
                encoding='utf-8',
            )
            for relative, body in {
                'VERSION': '26.12.28r172\n',
                'manage.py': 'print(2)\n',
                'epg/settings.py': 'DEBUG = False\n',
                'epg/wsgi.py': 'application = None\n',
                'docker/entrypoint.py': 'print(2)\n',
                'docker/nginx.conf': 'server {}\n',
                'web/keep.py': 'new\n',
                'web/new.py': 'new\n',
                **sensitive,
            }.items():
                path = stage / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(body, encoding='utf-8')
            archive_path = Path(folder) / 'source.tar.gz'
            with tarfile.open(archive_path, 'w:gz') as archive:
                for path in stage.rglob('*'):
                    if path.is_file():
                        archive.add(
                            path,
                            arcname='epg-console-test/' + path.relative_to(stage).as_posix(),
                            recursive=False,
                        )
            latest = {
                'repository': 'zsz520/epg-console',
                'branch': 'main',
                'mode': 'commit',
                'commit': 'b' * 40,
                'version': '26.12.28r172',
                'message': 'test update',
                'published_at': None,
                'requires_image': False,
                'archive_urls': ['https://example.invalid/archive.tar.gz'],
            }
            checked = {
                'update_available': True,
                'relation': 'newer_available',
                'requires_image': False,
                'latest': latest,
            }

            def download(urls, destination, accelerators, session):
                shutil.copyfile(archive_path, destination)

            def manage(root_arg, args, directory=None, static_root=None, timeout=180):
                if args == ['collectstatic', '--noinput']:
                    target = Path(static_root)
                    target.mkdir(parents=True, exist_ok=True)
                    (target / 'staticfiles.json').write_text('{}')
                    (target / 'new.js').write_text('new')
                if args == ['migrate', '--plan']:
                    return subprocess.CompletedProcess(
                        args, 0,
                        stdout='Planned operations:\n  No planned migration operations.\n',
                        stderr='',
                    )
                return subprocess.CompletedProcess(args, 0, stdout='ok', stderr='')

            with patch.object(code_update, 'check_latest', return_value=checked), \
                    patch.object(code_update, '_download_file', side_effect=download), \
                    patch.object(code_update, '_run_manage', side_effect=manage):
                result = code_update.apply_update(
                    restart=False,
                    root=root,
                    directory=data,
                    accelerators=[],
                )

            self.assertTrue(result['ok'])
            self.assertEqual(result['version'], '26.12.28r172')
            self.assertEqual(
                (root / 'web/keep.py').read_text(encoding='utf-8'), 'new\n'
            )
            self.assertTrue((root / 'web/new.py').is_file())
            self.assertFalse((root / 'web/old.py').exists())
            self.assertTrue((data / 'staticfiles/staticfiles.json').is_file())
            self.assertTrue((data / 'staticfiles/new.js').is_file())
            self.assertTrue(Path(result['backup']).is_file())


@override_settings(STORAGES=STATIC)
class CodeUpdateViewTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='epg-code-update-view-'))
        self.addCleanup(lambda: shutil.rmtree(self.data, ignore_errors=True))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        config = get_config()
        config.options = {}
        config.save()
        self.user = get_user_model().objects.create_superuser(
            username='admin', password='password', email='admin@example.test',
        )
        self.client = Client()
        self.client.force_login(self.user)

    def test_maintenance_page_shows_code_upgrade(self):
        response = self.client.get('/admin/maintenance/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '程序代码升级')
        self.assertContains(response, '检查 GitHub 更新')

    def test_admin_header_has_project_link(self):
        response = self.client.get('/admin/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="epg-project-link"')
        self.assertContains(response, 'https://github.com/zsz520/epg-console')
        self.assertContains(response, 'aria-label="我的项目（GitHub）"')
        self.assertContains(response, 'aria-label="查看前台"')
        self.assertNotContains(response, '<span>我的项目</span>')
        self.assertNotContains(response, '>查看前台 ')

    def test_code_check_and_apply_actions(self):
        info = {
            'update_available': True,
            'relation': 'newer_available',
            'requires_image': False,
            'checked_at': '2026-12-28T12:00:00Z',
            'latest': {
                'version': '26.12.28r172',
                'commit': 'c' * 40,
                'message': 'test update',
            },
        }
        result = {
            'ok': True,
            'version': '26.12.28r172',
            'previous_version': '26.12.28r171',
            'backup': str(self.data / 'backup.tar.gz'),
            'restart_scheduled': True,
        }
        with patch('web.code_update.cached_latest', return_value=None), \
                patch('web.code_update.current_info', return_value={
                    'version': '26.12.28r171', 'revision': 'd' * 40,
                    'source': 'image', 'writable': True,
                    'restart_supported': True,
                }), \
                patch('web.code_update.check_latest', return_value=info), \
                patch('web.code_update.apply_update', return_value=result):
            checked = self.client.post('/admin/maintenance/', {'action': 'code-check'})
            self.assertEqual(checked.status_code, 200)
            self.assertContains(checked, '立即升级到 26.12.28r172')
            applied = self.client.post(
                '/admin/maintenance/',
                {'action': 'code-apply', 'confirmed': 'on'},
            )
            self.assertEqual(applied.status_code, 200)
            self.assertContains(applied, '代码已更新')

    def test_code_apply_requires_confirmation(self):
        response = self.client.post('/admin/maintenance/', {'action': 'code-apply'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '请确认更新代码并重启服务')
