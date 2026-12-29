"""Push generated EPG files to a GitHub or Gitee repository."""
from pathlib import Path
import base64
import hashlib
import re
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone

PROVIDERS = {'github': 'GitHub', 'gitee': 'Gitee'}
PUSH_FILE_KEYS = ('all', 'all_gz', 'cc', 'cc_gz', 'local', 'local_gz',
                  'overseas', 'overseas_gz', 'test_m3u')
DEFAULT_PUSH_FILES = list(PUSH_FILE_KEYS[:-1])
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 150 * 1024 * 1024
DEFAULT_MESSAGE = '更新 EPG 节目单 {date}'


class PushError(Exception):
    pass


def push_file_choices(opts):
    names = {
        'all': opts.get('all_filename', 'all.xml'),
        'cc': opts.get('cc_filename', 'cc.xml'),
        'local': opts.get('local_filename', 'difang.xml'),
        'overseas': opts.get('overseas_filename', 'gat.xml'),
    }
    return [
        ('all', f"总表（{names['all']}）"),
        ('all_gz', f"总表压缩（{names['all']}.gz）"),
        ('cc', f"央视／卫视（{names['cc']}）"),
        ('cc_gz', f"央视／卫视压缩（{names['cc']}.gz）"),
        ('local', f"地方频道（{names['local']}）"),
        ('local_gz', f"地方频道压缩（{names['local']}.gz）"),
        ('overseas', f"港澳台／海外（{names['overseas']}）"),
        ('overseas_gz', f"港澳台／海外压缩（{names['overseas']}.gz）"),
        ('test_m3u', '测试播放列表（test.m3u）'),
    ]


def normalize_repo_path(value):
    raw = str(value or '').strip().replace('\\', '/')
    if not raw:
        return ''
    if raw.startswith('/') or re.search(r'[\x00-\x1f]', raw):
        raise PushError('仓库目录不能是绝对路径或包含控制字符。')
    parts = []
    for part in raw.split('/'):
        part = part.strip()
        if not part:
            continue
        if part in ('.', '..') or part.startswith(' ') or part.endswith(' '):
            raise PushError('仓库目录不能包含 .、..，也不能以空格开头或结尾。')
        parts.append(part)
    return '/'.join(parts)


def validate_config_values(data):
    errors = {}
    enabled = bool(data.get('git_push_enabled'))
    provider = str(data.get('git_push_provider') or '').strip()
    if provider not in PROVIDERS:
        errors['git_push_provider'] = '请选择 GitHub 或 Gitee。'

    def repo_part(key, label):
        value = str(data.get(key) or '').strip()
        if not value:
            if enabled:
                errors[key] = f'请填写{label}。'
            return ''
        if len(value) > 100 or value in ('.', '..') or re.search(r'[/\\\s?#<>"\'`]', value):
            errors[key] = f'{label}不能包含空白、斜杠或特殊字符，最多 100 字。'
        return value

    repo_part('git_push_owner', '仓库所有者')
    repo_part('git_push_repo', '仓库名称')

    branch = str(data.get('git_push_branch') or '').strip()
    if not branch:
        if enabled:
            errors['git_push_branch'] = '请填写目标分支。'
    elif (len(branch) > 100 or branch == '@' or branch.startswith('/') or branch.endswith('/')
          or branch.endswith('.') or '..' in branch or '//' in branch or '@{' in branch
          or re.search(r'[\x00-\x20~^:?*\[\\]', branch)):
        errors['git_push_branch'] = '分支名称无效，请填写仓库中已存在的分支。'

    try:
        normalize_repo_path(data.get('git_push_path', ''))
    except PushError as exc:
        errors['git_push_path'] = str(exc)

    files = data.get('git_push_files') or []
    if not isinstance(files, (list, tuple)) or any(key not in PUSH_FILE_KEYS for key in files):
        errors['git_push_files'] = '推送文件选择无效。'
    elif enabled and not files:
        errors['git_push_files'] = '请至少选择一个待推送文件。'

    token = str(data.get('git_push_token') or '').strip()
    if enabled and not token:
        errors['git_push_token'] = '启用 Git 仓库推送时请填写访问 Token。'
    if token and (len(token) > 500 or re.search(r'[\x00-\x20]', token)):
        errors['git_push_token'] = 'Token 格式无效，不能包含空白字符。'

    message = str(data.get('git_push_message') or '').strip()
    if message:
        if len(message) > 200 or re.search(r'[\r\n\x00-\x1f]', message):
            errors['git_push_message'] = '提交说明最多 200 字，且不能换行。'
    elif enabled:
        errors['git_push_message'] = '请填写提交说明。'

    author = str(data.get('git_push_author_name') or '').strip()
    email = str(data.get('git_push_author_email') or '').strip()
    if bool(author) != bool(email):
        errors['git_push_author_name'] = '提交作者名称和邮箱需同时填写或同时留空。'
    if len(author) > 100:
        errors['git_push_author_name'] = '提交作者名称最多 100 字。'
    if len(email) > 200:
        errors['git_push_author_email'] = '提交作者邮箱最多 200 字。'
    if email:
        try:
            validate_email(email)
        except ValidationError:
            errors['git_push_author_email'] = '提交作者邮箱格式无效。'

    if data.get('git_push_auto') and not enabled:
        errors['git_push_auto'] = '启用自动推送前请先启用 Git 仓库推送。'
    return errors


def config_status(opts):
    if not opts.get('git_push_enabled'):
        return False, '请先启用 Git 仓库推送。'
    errors = validate_config_values(opts)
    if errors:
        return False, next(iter(errors.values()))
    return True, ''


def config_summary(opts):
    ready, reason = config_status(opts)
    owner = str(opts.get('git_push_owner') or '').strip()
    repo = str(opts.get('git_push_repo') or '').strip()
    selected = set(opts.get('git_push_files') or [])
    files = [label for key, label in push_file_choices(opts) if key in selected]
    return {
        'enabled': bool(opts.get('git_push_enabled')),
        'auto': bool(opts.get('git_push_auto')),
        'provider': PROVIDERS.get(opts.get('git_push_provider'), ''),
        'repository': f'{owner}/{repo}' if owner and repo else '未配置',
        'branch': opts.get('git_push_branch') or '—',
        'path': normalize_repo_path(opts.get('git_push_path', '')) or '仓库根目录',
        'files': files,
        'token_configured': bool(opts.get('git_push_token')),
        'ready': ready,
        'reason': reason,
    }


def git_blob_sha(data):
    header = f'blob {len(data)}\0'.encode('ascii')
    return hashlib.sha1(header + data, usedforsecurity=False).hexdigest()


def selected_files(opts, root=None):
    from utils import general
    root = Path(root) if root is not None else Path(general.dirs['share'])
    from .xml_output import export_lock
    with export_lock(root):
        directory = normalize_repo_path(opts.get('git_push_path', ''))
        names = {
            'all': opts.get('all_filename', 'all.xml'),
            'cc': opts.get('cc_filename', 'cc.xml'),
            'local': opts.get('local_filename', 'difang.xml'),
            'overseas': opts.get('overseas_filename', 'gat.xml'),
        }
        wanted = list(opts.get('git_push_files') or [])
        if not wanted:
            raise PushError('未选择任何待推送文件。')
        if any(key not in PUSH_FILE_KEYS for key in wanted):
            raise PushError('推送文件选择无效。')
        result, seen, total = [], set(), 0
        for key in PUSH_FILE_KEYS:
            if key not in wanted:
                continue
            if key == 'test_m3u':
                name = 'test.m3u'
            else:
                sort = key[:-3] if key.endswith('_gz') else key
                name = names[sort] + ('.gz' if key.endswith('_gz') else '')
            if Path(name).name != name or name in ('.', '..') or '\\' in name or re.search(r'[\x00-\x1f]', name):
                raise PushError(f'导出文件名无效：{name}')
            path = root / name
            if path.is_symlink() or not path.is_file():
                raise PushError(f'待推送文件不存在：{name}，请先重新生成 XML。')
            size = path.stat().st_size
            if size == 0:
                raise PushError(f'待推送文件为空：{name}。')
            if size > MAX_FILE_BYTES:
                raise PushError(f'{name} 超过单文件 50 MiB 上限，无法通过仓库接口推送。')
            total += size
            if total > MAX_TOTAL_BYTES:
                raise PushError('待推送文件合计超过 150 MiB 上限，请减少推送文件。')
            data = path.read_bytes()
            remote = f'{directory}/{name}' if directory else name
            if remote in seen:
                raise PushError(f'推送目标路径重复：{remote}')
            seen.add(remote)
            result.append({'key': key, 'local_name': name, 'remote_path': remote,
                           'size': size, 'data': data, 'blob_sha': git_blob_sha(data)})
        return result


def commit_message(opts, now=None):
    local = (now or timezone.now()).astimezone(ZoneInfo('Asia/Shanghai'))
    template = str(opts.get('git_push_message') or DEFAULT_MESSAGE).strip()
    message = (template.replace('{date}', local.strftime('%Y-%m-%d'))
               .replace('{time}', local.strftime('%H:%M'))
               .replace('{site}', str(opts.get('site_name') or 'EPG 节目单')))
    return message[:500]


def _http_error(provider, status):
    label = PROVIDERS[provider]
    if status == 401:
        return f'{label} 访问令牌无效或已过期（HTTP 401）。'
    if status == 403:
        return f'{label} 访问令牌没有仓库写入权限，或触发限流（HTTP 403）。'
    if status == 404:
        return f'{label} 仓库、分支或接口不存在，或令牌无权访问（HTTP 404）。'
    if status in (409, 422):
        return f'{label} 拒绝提交，请检查分支保护、分支变化或文件大小（HTTP {status}）。'
    if status == 429:
        return f'{label} 请求过于频繁，请稍后重试（HTTP 429）。'
    if 300 <= status < 400:
        return f'{label} 接口发生重定向（HTTP {status}）。'
    if status >= 500:
        return f'{label} 服务暂时不可用（HTTP {status}）。'
    return f'{label} 请求失败（HTTP {status}）。'


class ApiClient:
    def __init__(self, provider, token, timeout=60, session=None):
        self.provider = provider
        self.token = token
        self.timeout = max(5, min(300, int(timeout or 60)))
        self.base = 'https://api.github.com' if provider == 'github' else 'https://gitee.com/api/v5'
        self.session = session or requests.Session()
        self._owns_session = session is None

    def close(self):
        if self._owns_session:
            self.session.close()

    def request(self, method, path, *, params=None, body=None, allow_not_found=False):
        headers = {'Accept': 'application/json', 'User-Agent': 'epg-console'}
        if self.provider == 'github':
            headers['Authorization'] = 'Bearer ' + self.token
            headers['X-GitHub-Api-Version'] = '2022-11-28'
        request_params = dict(params or {})
        request_body = dict(body) if body is not None else None
        if self.provider == 'gitee':
            if method.upper() == 'GET':
                request_params['access_token'] = self.token
            elif request_body is not None:
                request_body['access_token'] = self.token
            else:
                request_params['access_token'] = self.token
        try:
            response = self.session.request(
                method, self.base + path, params=request_params or None,
                json=request_body, headers=headers,
                timeout=(5, self.timeout), allow_redirects=False,
            )
        except requests.Timeout:
            raise PushError(f'连接 {PROVIDERS[self.provider]} 超时。') from None
        except requests.ConnectionError:
            raise PushError(f'连接 {PROVIDERS[self.provider]} 失败。') from None
        except requests.RequestException:
            raise PushError(f'{PROVIDERS[self.provider]} 请求失败。') from None
        if response.status_code == 404 and allow_not_found:
            return None
        if response.status_code < 200 or response.status_code >= 300:
            raise PushError(_http_error(self.provider, response.status_code))
        if response.status_code == 204:
            return {}
        try:
            return response.json()
        except (ValueError, AttributeError):
            raise PushError(f'{PROVIDERS[self.provider]} 接口返回格式异常。') from None


def _github_push(config, files, message, session=None):
    client = ApiClient('github', config['token'], config['timeout'], session)
    try:
        owner = quote(config['owner'], safe='')
        repo = quote(config['repo'], safe='')
        branch = quote(config['branch'], safe='')
        root = f'/repos/{owner}/{repo}'
        ref = client.request('GET', f'{root}/git/ref/heads/{branch}')
        parent = (ref or {}).get('object', {}).get('sha')
        if not parent:
            raise PushError('无法读取 GitHub 目标分支。')
        commit = client.request('GET', f'{root}/git/commits/{parent}')
        tree_sha = (commit or {}).get('tree', {}).get('sha')
        if not tree_sha:
            raise PushError('无法读取 GitHub 目标分支的目录树。')
        tree = client.request('GET', f'{root}/git/trees/{tree_sha}', params={'recursive': '1'})
        existing = {entry.get('path'): entry.get('sha') for entry in (tree or {}).get('tree', [])
                    if entry.get('type') == 'blob'}
        if (tree or {}).get('truncated'):
            for item in files:
                if item['remote_path'] in existing:
                    continue
                meta = client.request(
                    'GET', f'{root}/contents/{quote(item["remote_path"], safe="/")}',
                    params={'ref': config['branch']}, allow_not_found=True,
                )
                if isinstance(meta, dict) and meta.get('sha'):
                    existing[item['remote_path']] = meta['sha']
        changed = [item for item in files if existing.get(item['remote_path']) != item['blob_sha']]
        if not changed:
            return {'provider': 'github', 'changed': False, 'commit': parent,
                    'commits': [], 'files': [{'path': item['remote_path'], 'size': item['size'],
                                              'changed': False} for item in files]}
        entries = []
        for item in changed:
            blob = client.request('POST', f'{root}/git/blobs', body={
                'content': base64.b64encode(item['data']).decode('ascii'),
                'encoding': 'base64',
            })
            blob_sha = (blob or {}).get('sha')
            if not blob_sha:
                raise PushError('GitHub 未返回文件 Blob SHA。')
            entries.append({'path': item['remote_path'], 'mode': '100644',
                            'type': 'blob', 'sha': blob_sha})
        new_tree = client.request('POST', f'{root}/git/trees', body={
            'base_tree': tree_sha, 'tree': entries,
        })
        new_tree_sha = (new_tree or {}).get('sha')
        if not new_tree_sha:
            raise PushError('GitHub 未返回新目录树 SHA。')
        payload = {'message': message, 'tree': new_tree_sha, 'parents': [parent]}
        if config['author_name'] and config['author_email']:
            author = {'name': config['author_name'], 'email': config['author_email']}
            payload['author'] = author
            payload['committer'] = author
        created = client.request('POST', f'{root}/git/commits', body=payload)
        commit_sha = (created or {}).get('sha')
        if not commit_sha:
            raise PushError('GitHub 未返回提交 SHA。')
        client.request('PATCH', f'{root}/git/refs/heads/{branch}', body={
            'sha': commit_sha, 'force': False,
        })
        changed_paths = {item['remote_path'] for item in changed}
        return {'provider': 'github', 'changed': True, 'commit': commit_sha,
                'commits': [commit_sha],
                'files': [{'path': item['remote_path'], 'size': item['size'],
                           'changed': item['remote_path'] in changed_paths} for item in files]}
    finally:
        client.close()


def _gitee_push(config, files, message, session=None):
    client = ApiClient('gitee', config['token'], config['timeout'], session)
    try:
        owner = quote(config['owner'], safe='')
        repo = quote(config['repo'], safe='')
        branch = quote(config['branch'], safe='')
        root = f'/repos/{owner}/{repo}'
        client.request('GET', f'{root}/branches/{branch}')
        results, commits = [], []
        for item in files:
            path = quote(item['remote_path'], safe='/')
            meta = client.request('GET', f'{root}/contents/{path}',
                                  params={'ref': config['branch']}, allow_not_found=True)
            if isinstance(meta, list):
                raise PushError(f'Gitee 目标路径是目录，无法写入文件：{item["remote_path"]}。')
            existing = meta.get('sha') if isinstance(meta, dict) else None
            if existing == item['blob_sha']:
                results.append({'path': item['remote_path'], 'size': item['size'], 'changed': False})
                continue
            body = {
                'content': base64.b64encode(item['data']).decode('ascii'),
                'message': message,
                'branch': config['branch'],
            }
            if existing:
                body['sha'] = existing
                method = 'PUT'
            else:
                method = 'POST'
            if config['author_name'] and config['author_email']:
                body['committer[name]'] = config['author_name']
                body['committer[email]'] = config['author_email']
                body['author[name]'] = config['author_name']
                body['author[email]'] = config['author_email']
            response = client.request(method, f'{root}/contents/{path}', body=body)
            commit_sha = ((response or {}).get('commit') or {}).get('sha') or (response or {}).get('sha')
            if commit_sha:
                commits.append(commit_sha)
            results.append({'path': item['remote_path'], 'size': item['size'], 'changed': True})
        changed = any(row['changed'] for row in results)
        return {'provider': 'gitee', 'changed': changed,
                'commit': commits[-1] if commits else None, 'commits': commits, 'files': results}
    finally:
        client.close()


def push_repository(opts, root=None, session=None, now=None):
    if not opts.get('git_push_enabled'):
        raise PushError('请先启用 Git 仓库推送。')
    errors = validate_config_values(opts)
    if errors:
        raise PushError('；'.join(list(errors.values())[:3]))
    files = selected_files(opts, root)
    message = commit_message(opts, now)
    config = {
        'provider': opts['git_push_provider'],
        'owner': str(opts['git_push_owner']).strip(),
        'repo': str(opts['git_push_repo']).strip(),
        'branch': str(opts['git_push_branch']).strip(),
        'token': str(opts['git_push_token']).strip(),
        'timeout': int(opts.get('git_push_timeout_seconds') or 60),
        'author_name': str(opts.get('git_push_author_name') or '').strip(),
        'author_email': str(opts.get('git_push_author_email') or '').strip(),
    }
    result = (_github_push(config, files, message, session)
              if config['provider'] == 'github'
              else _gitee_push(config, files, message, session))
    result.update({
        'provider': config['provider'],
        'repository': f"{config['owner']}/{config['repo']}",
        'branch': config['branch'],
        'message': message,
        'changed_count': sum(1 for row in result['files'] if row['changed']),
    })
    return result


def run(task):
    from .models import Task
    from .options import options
    try:
        result = push_repository(options())
    except PushError as exc:
        message = f'推送失败：{exc}'
        Task.objects.filter(pk=task.pk).update(status='failed', summary=message)
        print(message, flush=True)
        return
    except Exception as exc:
        print(f'Git 推送内部错误：{type(exc).__name__}', flush=True)
        Task.objects.filter(pk=task.pk).update(status='failed', summary='推送失败：程序处理异常，请查看任务日志。')
        return
    label = PROVIDERS[result['provider']]
    if result['changed']:
        commit = result.get('commit') or ''
        summary = (f"已推送到 {label} {result['repository']} ({result['branch']})："
                   f"{result['changed_count']} 个文件更新"
                   + (f"，提交 {commit[:12]}" if commit else '') + '。')
    else:
        summary = f"{label} {result['repository']} ({result['branch']}) 文件已是最新，无需提交。"
    Task.objects.filter(pk=task.pk).update(status='success', summary=summary, details=[{
        'provider': result['provider'], 'provider_label': label,
        'repository': result['repository'],
        'branch': result['branch'], 'commit': result.get('commit'),
        'commits': result.get('commits', []), 'files': result['files'],
        'message': result['message'],
    }])
    print(summary, flush=True)


def queue_after_export(source_task):
    from .options import options
    from .tasks import enqueue
    try:
        opts = options()
        if not opts.get('git_push_enabled') or not opts.get('git_push_auto'):
            return None
        ready, reason = config_status(opts)
        if not ready:
            print(f'自动 Git 推送未执行：{reason}', flush=True)
            return None
        params = {
            'automatic': True, 'trigger_task': source_task.pk,
            'provider': opts['git_push_provider'],
            'repository': f"{opts['git_push_owner']}/{opts['git_push_repo']}",
            'branch': opts['git_push_branch'],
        }
        task, created = enqueue('push', user=source_task.requested_by, params=params)
        if created:
            print(f'Git 推送任务 #{task.pk} 已排队。', flush=True)
        return task
    except Exception as exc:
        print(f'自动 Git 推送排队失败：{type(exc).__name__}', flush=True)
        return None
