import base64
import copy
import datetime
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from web.git_push import (PushError, commit_message, config_status, config_summary,
                          git_blob_sha, push_repository, queue_after_export, run,
                          selected_files, validate_config_values)
from web.models import Task
from web.options import DEFAULTS
from web.runtime_config import get_config
from web.xml_output import export_lock

STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def valid_options(**changes):
    data = copy.deepcopy(DEFAULTS)
    data.update({
        'git_push_enabled': True,
        'git_push_provider': 'github',
        'git_push_owner': 'zsz520',
        'git_push_repo': 'epg',
        'git_push_branch': 'main',
        'git_push_token': 'ghp_secret_token',
        'git_push_path': 'epg',
        'git_push_files': ['all', 'all_gz'],
        'git_push_message': '更新 EPG 节目单 {date} {time} {site}',
        'site_name': 'EPG 测试',
    })
    data.update(changes)
    return data


class FakeResponse:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data if data is not None else {}

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError(f'Unexpected request: {method} {url}')
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class GitPushClientTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.all_bytes = b'<tv><channel id="one"/></tv>'
        self.gz_bytes = b'compressed-epg'
        (self.root / 'all.xml').write_bytes(self.all_bytes)
        (self.root / 'all.xml.gz').write_bytes(self.gz_bytes)
        (self.root / 'cc.xml').write_bytes(b'<tv/>')
        (self.root / 'test.m3u').write_text('#EXTM3U\n', encoding='utf-8')

    def tearDown(self):
        self.temp.cleanup()

    def test_file_selection_and_commit_message(self):
        opts = valid_options(git_push_files=['all', 'all_gz', 'test_m3u'])
        with patch('web.xml_output.export_lock', wraps=export_lock) as lock:
            files = selected_files(opts, self.root)
            lock.assert_called_once_with(self.root)
        self.assertEqual([row['remote_path'] for row in files],
                         ['epg/all.xml', 'epg/all.xml.gz', 'epg/test.m3u'])
        self.assertEqual(files[0]['blob_sha'], git_blob_sha(self.all_bytes))
        message = commit_message(
            valid_options(git_push_message='{site} {date} {time}'),
            datetime.datetime(2026, 12, 24, 16, 30, tzinfo=datetime.timezone.utc),
        )
        self.assertEqual(message, 'EPG 测试 2026-12-25 00:30')
        (self.root / 'all.xml').unlink()
        with self.assertRaises(PushError):
            selected_files(opts, self.root)

    def test_file_size_and_config_validation(self):
        opts = valid_options(git_push_files=['all'])
        with patch('web.git_push.MAX_FILE_BYTES', 1):
            with self.assertRaises(PushError):
                selected_files(opts, self.root)
        self.assertEqual(validate_config_values(valid_options()), {})
        self.assertIn('git_push_token', validate_config_values(valid_options(git_push_token='')))
        self.assertIn('git_push_path', validate_config_values(valid_options(git_push_path='../x')))
        self.assertIn('git_push_branch', validate_config_values(valid_options(git_push_branch='bad branch')))
        self.assertIn('git_push_author_name',
                      validate_config_values(valid_options(git_push_author_name='Name')))
        self.assertIn('git_push_auto',
                      validate_config_values(valid_options(git_push_enabled=False, git_push_auto=True)))
        ready, reason = config_status(valid_options())
        self.assertTrue(ready, reason)
        summary = config_summary(valid_options())
        self.assertEqual(summary['repository'], 'zsz520/epg')
        self.assertTrue(summary['ready'])
        self.assertNotIn('ghp_secret_token', json.dumps(summary))

    def test_github_atomic_commit_flow(self):
        opts = valid_options(
            git_push_author_name='EPG Bot', git_push_author_email='bot@example.invalid',
        )
        existing_gz = git_blob_sha(self.gz_bytes)
        session = FakeSession(
            FakeResponse(200, {'object': {'sha': 'parent1'}}),
            FakeResponse(200, {'tree': {'sha': 'tree1'}}),
            FakeResponse(200, {'truncated': False, 'tree': [
                {'path': 'epg/all.xml', 'type': 'blob', 'sha': 'old-sha'},
                {'path': 'epg/all.xml.gz', 'type': 'blob', 'sha': existing_gz},
            ]}),
            FakeResponse(201, {'sha': 'blob1'}),
            FakeResponse(201, {'sha': 'tree2'}),
            FakeResponse(201, {'sha': 'commit2'}),
            FakeResponse(200, {'object': {'sha': 'commit2'}}),
        )
        result = push_repository(opts, root=self.root, session=session)
        self.assertTrue(result['changed'])
        self.assertEqual(result['commit'], 'commit2')
        self.assertEqual(result['changed_count'], 1)
        self.assertEqual(result['files'][0]['changed'], True)
        self.assertEqual(result['files'][1]['changed'], False)
        self.assertEqual([call[0] for call in session.calls],
                         ['GET', 'GET', 'GET', 'POST', 'POST', 'POST', 'PATCH'])
        self.assertEqual(session.calls[0][1],
                         'https://api.github.com/repos/zsz520/epg/git/ref/heads/main')
        self.assertEqual(session.calls[0][2]['headers']['Authorization'], 'Bearer ghp_secret_token')
        blob_body = session.calls[3][2]['json']
        self.assertEqual(base64.b64decode(blob_body['content']), self.all_bytes)
        self.assertEqual(blob_body['encoding'], 'base64')
        tree_body = session.calls[4][2]['json']
        self.assertEqual(tree_body['base_tree'], 'tree1')
        self.assertEqual(tree_body['tree'][0]['path'], 'epg/all.xml')
        commit_body = session.calls[5][2]['json']
        self.assertEqual(commit_body['parents'], ['parent1'])
        self.assertEqual(commit_body['author']['name'], 'EPG Bot')
        self.assertEqual(session.calls[6][2]['json'], {'sha': 'commit2', 'force': False})

    def test_github_noop_and_truncated_tree_fallback(self):
        sha_all, sha_gz = git_blob_sha(self.all_bytes), git_blob_sha(self.gz_bytes)
        noop = FakeSession(
            FakeResponse(200, {'object': {'sha': 'parent1'}}),
            FakeResponse(200, {'tree': {'sha': 'tree1'}}),
            FakeResponse(200, {'truncated': False, 'tree': [
                {'path': 'epg/all.xml', 'type': 'blob', 'sha': sha_all},
                {'path': 'epg/all.xml.gz', 'type': 'blob', 'sha': sha_gz},
            ]}),
        )
        result = push_repository(valid_options(), root=self.root, session=noop)
        self.assertFalse(result['changed'])
        self.assertEqual(result['commit'], 'parent1')
        self.assertEqual([call[0] for call in noop.calls], ['GET', 'GET', 'GET'])
        truncated = FakeSession(
            FakeResponse(200, {'object': {'sha': 'parent1'}}),
            FakeResponse(200, {'tree': {'sha': 'tree1'}}),
            FakeResponse(200, {'truncated': True, 'tree': []}),
            FakeResponse(200, {'sha': sha_all}),
            FakeResponse(200, {'sha': sha_gz}),
        )
        result = push_repository(valid_options(), root=self.root, session=truncated)
        self.assertFalse(result['changed'])
        self.assertEqual([call[0] for call in truncated.calls], ['GET'] * 5)

    def test_gitee_updates_existing_and_creates_new_files(self):
        opts = valid_options(
            git_push_provider='gitee', git_push_token='gitee_secret',
            git_push_files=['all', 'cc'],
            git_push_author_name='EPG Bot', git_push_author_email='bot@example.invalid',
        )
        session = FakeSession(
            FakeResponse(200, {'name': 'main'}),
            FakeResponse(200, {'sha': 'old-sha'}),
            FakeResponse(201, {'commit': {'sha': 'c1'}}),
            FakeResponse(404, {}),
            FakeResponse(201, {'commit': {'sha': 'c2'}}),
        )
        result = push_repository(opts, root=self.root, session=session)
        self.assertTrue(result['changed'])
        self.assertEqual(result['commits'], ['c1', 'c2'])
        self.assertEqual(result['commit'], 'c2')
        self.assertEqual(result['changed_count'], 2)
        self.assertEqual([call[0] for call in session.calls], ['GET', 'GET', 'PUT', 'GET', 'POST'])
        self.assertEqual(session.calls[1][2]['params']['access_token'], 'gitee_secret')
        update_body = session.calls[2][2]['json']
        self.assertEqual(update_body['sha'], 'old-sha')
        self.assertEqual(update_body['access_token'], 'gitee_secret')
        self.assertEqual(update_body['committer[name]'], 'EPG Bot')
        self.assertEqual(base64.b64decode(update_body['content']), self.all_bytes)
        create_body = session.calls[4][2]['json']
        self.assertNotIn('sha', create_body)
        self.assertEqual(create_body['branch'], 'main')
        self.assertEqual(create_body['access_token'], 'gitee_secret')

    def test_gitee_noop_and_safe_errors(self):
        sha_all, sha_gz = git_blob_sha(self.all_bytes), git_blob_sha(self.gz_bytes)
        noop = FakeSession(
            FakeResponse(200, {'name': 'main'}),
            FakeResponse(200, {'sha': sha_all}),
            FakeResponse(200, {'sha': sha_gz}),
        )
        result = push_repository(valid_options(git_push_provider='gitee'), root=self.root, session=noop)
        self.assertFalse(result['changed'])
        self.assertEqual([call[0] for call in noop.calls], ['GET', 'GET', 'GET'])
        error = FakeSession(FakeResponse(401, {}))
        with self.assertRaises(PushError) as caught:
            push_repository(valid_options(), root=self.root, session=error)
        message = str(caught.exception)
        self.assertIn('401', message)
        self.assertNotIn('ghp_secret_token', message)
        self.assertNotIn('api.github.com', message)
        timeout = FakeSession(requests.Timeout('secret-url'))
        with self.assertRaises(PushError) as caught:
            push_repository(valid_options(git_push_provider='gitee'), root=self.root, session=timeout)
        self.assertNotIn('gitee_secret', str(caught.exception))
        self.assertNotIn('gitee.com', str(caught.exception))

    @override_settings(STORAGES=STATIC)
    def test_task_run_records_safe_result_and_failure(self):
        config = get_config()
        config.options = valid_options()
        config.save()
        task = Task.objects.create(kind='push')
        result = {
            'provider': 'github', 'repository': 'zsz520/epg', 'branch': 'main',
            'commit': 'abcdef1234567890', 'commits': ['abcdef1234567890'],
            'changed': True, 'changed_count': 1, 'message': '更新',
            'files': [{'path': 'epg/all.xml', 'size': 10, 'changed': True}],
        }
        with patch('web.git_push.push_repository', return_value=result):
            run(task)
        task.refresh_from_db()
        self.assertEqual(task.status, 'success')
        self.assertIn('zsz520/epg', task.summary)
        self.assertNotIn('ghp_secret_token', json.dumps(task.details))
        failed = Task.objects.create(kind='push')
        with patch('web.git_push.push_repository', side_effect=PushError('访问令牌无效（HTTP 401）。')):
            run(failed)
        failed.refresh_from_db()
        self.assertEqual(failed.status, 'failed')
        self.assertIn('HTTP 401', failed.summary)


@override_settings(STORAGES=STATIC)
class GitPushSettingsTests(TestCase):
    def setUp(self):
        self.config = get_config()
        self.config.options = {}
        self.config.save()

    def form(self, **data):
        from web.settings_form import SettingsForm
        base = {
            'task_timeout_seconds': 3600, 'source_timeout_seconds': 120,
            '_settings_full': '1', '_settings_version': '8', '_git_push_version': '1',
        }
        base.update(data)
        return SettingsForm(base, instance=self.config)

    def valid_data(self, **changes):
        data = {
            'git_push_enabled': 'on', 'git_push_provider': 'github',
            'git_push_owner': 'zsz520', 'git_push_repo': 'epg',
            'git_push_branch': 'main', 'git_push_token': 'ghp_form_token',
            'git_push_path': 'epg', 'git_push_files': ['all', 'all_gz'],
            'git_push_message': '更新 {date}', 'git_push_timeout_seconds': '60',
        }
        data.update(changes)
        return data

    def test_token_is_write_only_preserved_and_clearable(self):
        self.config.options.update({
            'git_push_enabled': True, 'git_push_provider': 'github',
            'git_push_owner': 'zsz520', 'git_push_repo': 'epg',
            'git_push_branch': 'main', 'git_push_token': 'saved-secret-token',
            'git_push_files': ['all', 'all_gz'], 'git_push_message': '更新 {date}',
        })
        self.config.save()
        user = get_user_model().objects.create_superuser('git-settings', password='test')
        self.client.force_login(user)
        page = self.client.get('/admin/settings/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Git 仓库推送')
        self.assertNotContains(page, 'saved-secret-token')
        form = self.form(**self.valid_data(git_push_token=''))
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(self.config.options['git_push_token'], 'saved-secret-token')
        clear = self.form(**self.valid_data(git_push_enabled='', git_push_token='', _clear_git_token='1'))
        self.assertTrue(clear.is_valid(), clear.errors)
        clear.save()
        self.assertEqual(self.config.options['git_push_token'], '')
        both = self.form(**self.valid_data(git_push_token='new', _clear_git_token='1'))
        self.assertFalse(both.is_valid())

    def test_full_form_missing_enable_switch_turns_push_off(self):
        self.config.options.update({
            'git_push_enabled': True, 'git_push_provider': 'github',
            'git_push_owner': 'zsz520', 'git_push_repo': 'epg',
            'git_push_branch': 'main', 'git_push_token': 'saved-token',
            'git_push_files': ['all'], 'git_push_message': '更新',
        })
        self.config.save()
        data = self.valid_data(git_push_token='')
        data.pop('git_push_enabled')
        form = self.form(**data)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.config.refresh_from_db()
        self.assertFalse(self.config.options['git_push_enabled'])
        self.assertEqual(self.config.options['git_push_token'], 'saved-token')

    def test_old_form_preserves_git_push_options(self):
        self.config.options.update({
            'git_push_enabled': True, 'git_push_provider': 'gitee',
            'git_push_owner': 'owner', 'git_push_repo': 'repo',
            'git_push_branch': 'master', 'git_push_token': 'old-token',
            'git_push_files': ['all'], 'git_push_message': '更新',
        })
        self.config.save()
        from web.settings_form import SettingsForm
        form = SettingsForm({'task_timeout_seconds': 3600, 'source_timeout_seconds': 120,
                             '_settings_full': '1', '_settings_version': '8'}, instance=self.config)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data['git_push_enabled'])
        self.assertEqual(form.cleaned_data['git_push_provider'], 'gitee')
        self.assertEqual(form.cleaned_data['git_push_token'], 'old-token')
        self.assertEqual(form.cleaned_data['git_push_files'], ['all'])

    def test_validation_requires_target_token_files_and_author_pair(self):
        self.assertFalse(self.form(**self.valid_data(git_push_owner='')).is_valid())
        self.assertFalse(self.form(**self.valid_data(git_push_repo='')).is_valid())
        self.assertFalse(self.form(**self.valid_data(git_push_token='')).is_valid())
        self.assertFalse(self.form(**self.valid_data(git_push_files=[])).is_valid())
        self.assertFalse(self.form(**self.valid_data(git_push_auto='on', git_push_enabled='')).is_valid())
        self.assertFalse(self.form(**self.valid_data(git_push_path='../bad')).is_valid())
        self.assertFalse(self.form(**self.valid_data(git_push_author_name='Bot')).is_valid())
        valid = self.form(**self.valid_data())
        self.assertTrue(valid.is_valid(), valid.errors)

    def test_manual_push_start_and_operations_entry(self):
        user = get_user_model().objects.create_superuser('git-push-admin', password='test')
        self.client.force_login(user)
        self.assertEqual(self.client.post('/admin/operations/start/', {'kind': 'push'}).status_code, 400)
        self.config.options.update({
            'git_push_enabled': True, 'git_push_provider': 'github',
            'git_push_owner': 'zsz520', 'git_push_repo': 'epg',
            'git_push_branch': 'main', 'git_push_token': 'secret-token',
            'git_push_files': ['all'], 'git_push_message': '更新 {date}',
        })
        self.config.save()
        response = self.client.post('/admin/operations/start/', {'kind': 'push'})
        self.assertEqual(response.status_code, 302)
        task = Task.objects.get(kind='push')
        self.assertEqual(task.params['repository'], 'zsz520/epg')
        self.assertNotIn('secret-token', json.dumps(task.params))
        operations = self.client.get('/admin/operations/')
        self.assertContains(operations, '<option value="push">推送到 Git 仓库</option>', html=False)
        dashboard = self.client.get('/admin/')
        self.assertTrue(dashboard.context['git_push_ready'])
        self.assertEqual(dashboard.context['git_push_summary']['repository'], 'zsz520/epg')
        self.assertContains(dashboard, 'Git 仓库推送状态')
        settings = self.client.get('/admin/settings/')
        self.assertNotIn('git_push_summary', settings.context)
        self.assertNotContains(settings, 'Git 仓库推送状态')

    def test_manual_push_requires_csrf(self):
        user = get_user_model().objects.create_superuser('git-csrf-admin', password='test')
        self.config.options.update({
            'git_push_enabled': True, 'git_push_provider': 'github',
            'git_push_owner': 'zsz520', 'git_push_repo': 'epg',
            'git_push_branch': 'main', 'git_push_token': 'csrf-secret',
            'git_push_files': ['all'], 'git_push_message': '更新 {date}',
        })
        self.config.save()
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get('/admin/operations/')
        self.assertEqual(page.status_code, 200)
        token = page.cookies['csrftoken'].value
        self.assertEqual(client.post('/admin/operations/start/', {'kind': 'push'}).status_code, 403)
        response = client.post('/admin/operations/start/', {'kind': 'push'}, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 302)

    def test_auto_queue_after_export_and_task_deduplication(self):
        self.config.options.update({
            'git_push_enabled': True, 'git_push_auto': True, 'git_push_provider': 'gitee',
            'git_push_owner': 'owner', 'git_push_repo': 'repo',
            'git_push_branch': 'master', 'git_push_token': 'secret-token',
            'git_push_files': ['all'], 'git_push_message': '更新 {date}',
        })
        self.config.save()
        source = Task.objects.create(kind='xml')
        with patch('web.tasks.enqueue', return_value=(Task(pk=77), True)) as enqueue:
            result = queue_after_export(source)
        self.assertEqual(result.pk, 77)
        args, kwargs = enqueue.call_args
        self.assertEqual(args[0], 'push')
        self.assertEqual(kwargs['params']['repository'], 'owner/repo')
        self.assertNotIn('secret-token', json.dumps(kwargs['params']))
        existing = Task.objects.create(kind='push', status='queued', params={'x': 1})
        from web.tasks import enqueue as real_enqueue
        task, created = real_enqueue('push', params={'different': True})
        self.assertFalse(created)
        self.assertEqual(task.pk, existing.pk)

    def test_task_runner_dispatches_push_and_auto_queues_after_xml_export(self):
        from web.task_runner import main
        self.config.options.update({
            'git_push_enabled': True, 'git_push_auto': True, 'git_push_provider': 'github',
            'git_push_owner': 'zsz520', 'git_push_repo': 'epg',
            'git_push_branch': 'main', 'git_push_token': 'runner-secret',
            'git_push_files': ['all'], 'git_push_message': '更新 {date}',
        })
        self.config.save()
        push = Task.objects.create(kind='push')
        with patch('web.git_push.run') as run_push:
            main(push.pk)
        run_push.assert_called_once_with(push)
        xml = Task.objects.create(kind='xml')
        with patch('crawl.crawl.gen_xml', return_value=(0, '/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'), \
                patch('web.git_push.queue_after_export') as queued:
            main(xml.pk)
        queued.assert_called_once_with(xml)
        self.assertIn('GitHub', Task.objects.create(
            kind='push', params={'provider': 'github', 'repository': 'zsz520/epg'}
        ).source_label)

    def test_change_history_excludes_git_token(self):
        user = get_user_model().objects.create_superuser('git-history', password='test')
        config = get_config()
        from web.change_history import capture
        with self.captureOnCommitCallbacks(execute=True):
            with capture(user, '保存 Git 推送设置'):
                config.options = {**config.options, 'git_push_token': 'history-secret-token',
                                  'git_push_repo': 'epg'}
                config.save()
        from web.models import ChangeSet
        record = ChangeSet.objects.latest('pk')
        self.assertNotIn('history-secret-token', json.dumps(record.entries))
        self.assertIn('epg', json.dumps(record.entries))

    def test_push_task_detail_renders_safe_summary(self):
        user = get_user_model().objects.create_superuser('push-detail-admin', password='test')
        task = Task.objects.create(
            kind='push', status='success', summary='已推送', source='',
            params={'provider': 'github', 'repository': 'zsz520/epg', 'branch': 'main'},
            details=[{'provider': 'github', 'provider_label': 'GitHub',
                      'repository': 'zsz520/epg', 'branch': 'main',
                      'commit': 'abcdef123456', 'files': [{'path': 'epg/all.xml'}]}],
        )
        self.client.force_login(user)
        response = self.client.get(f'/admin/operations/{task.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '推送到 GitHub')
        self.assertContains(response, 'zsz520/epg')
        self.assertContains(response, 'abcdef123456')
