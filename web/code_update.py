"""Fast in-container code updates from GitHub main.

The Docker image stays unchanged. The updated source tree is validated and
copied into /app, persistent static assets are swapped under /data, and the
container supervisor is asked to exit so Docker restarts it with the new code.
"""
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urljoin, urlsplit

import requests


REPOSITORY = 'zsz520/epg-console'
BRANCH = 'main'
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_EXTRACTED_BYTES = 160 * 1024 * 1024
MAX_FILES = 20000
CACHE_SECONDS = 60
IMAGE_SENSITIVE = ('Dockerfile', 'requirements.txt', 'docker/requirements.lock')
DEFAULT_ACCELERATOR_HOSTS = ()
REQUIRED_FILES = (
    'manage.py',
    'epg/settings.py',
    'epg/wsgi.py',
    'docker/entrypoint.py',
    'docker/nginx.conf',
    'VERSION',
)
VERSION_PATTERN = re.compile(r'^(\d{2})\.(\d{2})\.(\d{2})(?:r(\d+))?$')


class CodeUpdateError(ValueError):
    """A code update could not be checked, staged, validated or applied."""


def repository():
    value = (os.getenv('EPG_CODE_UPDATE_REPO') or REPOSITORY).strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value):
        raise CodeUpdateError('代码仓库名称无效。')
    return value


def branch():
    value = (os.getenv('EPG_CODE_UPDATE_BRANCH') or BRANCH).strip()
    if (
        not value
        or '..' in value
        or value.startswith('/')
        or value.endswith('/')
        or not re.fullmatch(r'[A-Za-z0-9._/-]+', value)
    ):
        raise CodeUpdateError('代码分支名称无效。')
    return value


def data_dir():
    return Path(os.getenv('EPG_DATA_DIR', '/data'))


def app_root():
    return Path(os.getenv('EPG_CODE_ROOT', '/app'))


def is_container():
    return Path('/.dockerenv').exists() or Path('/run/.containerenv').exists()


def _read_json(path, default=None):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default
    return value if isinstance(value, dict) else default


def _read_text(path):
    try:
        return Path(path).read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    os.replace(temporary, path)


def current_info(root=None):
    root = Path(root or app_root())
    version = _read_text(root / 'VERSION') or 'unknown'
    metadata = _read_json(root / '.code-update.json', {}) or {}
    build = _read_json(root / 'build-info.json', {}) or {}
    revision = metadata.get('commit') or build.get('revision') or ''
    if metadata:
        source = 'code-update'
    elif build.get('revision'):
        source = 'image'
    else:
        source = 'unknown'
    return {
        'version': version,
        'revision': revision,
        'built_at': metadata.get('installed_at') or build.get('built_at'),
        'source': source,
        'writable': os.access(root, os.W_OK),
        'restart_supported': is_container(),
        'app_root': str(root),
    }


def _version_key(value):
    match = VERSION_PATTERN.fullmatch(str(value or '').strip())
    if not match:
        return None
    year, month, day, revision = match.groups()
    return (int(year), int(month), int(day), int(revision or 0))


def compare_versions(current, latest):
    current_key = _version_key(current)
    latest_key = _version_key(latest)
    if current_key and latest_key:
        if latest_key > current_key:
            return 'newer_available'
        if latest_key < current_key:
            return 'current_newer'
        return 'same'
    if latest and current and latest != current:
        return 'different'
    return 'same'


def normalize_accelerators(values):
    if isinstance(values, str):
        values = values.splitlines()
    if values is None:
        values = []
    if not isinstance(values, (list, tuple)):
        raise CodeUpdateError('GitHub 加速前缀必须是多行文本或字符串数组。')
    result = []
    for raw in values:
        value = str(raw or '').strip()
        if not value or value.startswith('#'):
            continue
        if len(value) > 500:
            raise CodeUpdateError('GitHub 加速地址过长。')
        template = value if '{url}' in value else value.rstrip('/') + '/{url}'
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise CodeUpdateError('GitHub 加速地址不能包含控制字符。')
        probe = template.replace('{url}', 'https://github.com/zsz520/epg-console')
        parts = urlsplit(probe)
        if (
            parts.scheme != 'https'
            or not parts.hostname
            or parts.username
            or parts.password
            or parts.fragment
        ):
            raise CodeUpdateError(
                'GitHub 加速前缀必须是 HTTPS 前缀，或包含 {url} 的模板，且不能包含账号密码或片段。'
            )
        allowed = {
            item.strip().rstrip('.').casefold()
            for item in os.getenv(
                'EPG_CODE_UPDATE_ACCELERATOR_HOSTS',
                ','.join(DEFAULT_ACCELERATOR_HOSTS),
            ).split(',')
            if item.strip()
        }
        if parts.hostname.rstrip('.').casefold() not in allowed:
            raise CodeUpdateError(
                'GitHub 加速地址主机未列入允许列表；请先配置 '
                'EPG_CODE_UPDATE_ACCELERATOR_HOSTS。'
            )
        if template not in result:
            result.append(template)
    if len(result) > 10:
        raise CodeUpdateError('GitHub 加速前缀最多配置 10 个。')
    return result


def configured_accelerators(values=None):
    if values is not None:
        return normalize_accelerators(values)
    environment = os.getenv('EPG_CODE_UPDATE_ACCELERATORS')
    if environment is not None:
        return normalize_accelerators(environment)
    try:
        from .options import options
        return normalize_accelerators(options().get('code_update_github_accelerators'))
    except CodeUpdateError:
        raise
    except Exception:
        return []


def accelerated_urls(url, accelerators=None):
    result = [url]
    for template in normalize_accelerators(accelerators or []):
        candidate = template.replace('{url}', url)
        if candidate not in result:
            result.append(candidate)
    return result


def _failure_reason(exc):
    from crawl.proxy_transport import failure_reason
    return failure_reason(exc) if isinstance(exc, requests.RequestException) else str(exc)


def _shown_errors(errors):
    if len(errors) <= 4:
        return errors
    return errors[:2] + ['…'] + errors[-2:]


def _request_text(urls, accelerators, session, *, headers=None, timeout=(5, 20)):
    errors = []
    for url in urls:
        for candidate in accelerated_urls(url, accelerators):
            try:
                with _safe_get(
                    session, candidate, timeout=timeout, stream=False,
                    headers=headers,
                ) as response:
                    if response.status_code == 200:
                        return response.text
                    errors.append(f'HTTP {response.status_code}')
            except (requests.RequestException, ValueError) as exc:
                errors.append(
                    _failure_reason(exc)
                    if isinstance(exc, requests.RequestException)
                    else str(exc)
                )
    shown = _shown_errors(errors)
    raise CodeUpdateError('无法连接 GitHub：' + '；'.join(dict.fromkeys(shown))[:500])


def _download_file(urls, destination, accelerators, session):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    errors = []
    for url in urls:
        for candidate in accelerated_urls(url, accelerators):
            temporary = destination.with_name(destination.name + '.part')
            try:
                with _safe_get(
                    session, candidate, timeout=(5, 60), stream=True,
                ) as response:
                    if response.status_code != 200:
                        errors.append(f'HTTP {response.status_code}')
                        continue
                    total = 0
                    with open(temporary, 'wb') as output:
                        for chunk in response.iter_content(65536):
                            total += len(chunk)
                            if total > MAX_ARCHIVE_BYTES:
                                raise CodeUpdateError('GitHub 源码包超过 50 MiB 上限。')
                            output.write(chunk)
                if total == 0:
                    errors.append('空响应')
                    continue
                if not tarfile.is_tarfile(temporary):
                    errors.append('返回内容不是有效的源码包')
                    temporary.unlink(missing_ok=True)
                    continue
                os.replace(temporary, destination)
                return candidate
            except CodeUpdateError:
                temporary.unlink(missing_ok=True)
                raise
            except (requests.RequestException, OSError, ValueError) as exc:
                temporary.unlink(missing_ok=True)
                errors.append(
                    _failure_reason(exc)
                    if isinstance(exc, requests.RequestException)
                    else str(exc)
                )
    shown = _shown_errors(errors)
    raise CodeUpdateError('下载 GitHub 源码失败：' + '；'.join(dict.fromkeys(shown))[:500])


def _safe_get(session, url, *, stream, timeout, headers=None):
    from .url_policy import validate_fetch_url
    current = url
    for _ in range(6):
        validate_fetch_url(current, https_only=True)
        response = session.get(
            current,
            headers=headers,
            stream=stream,
            timeout=timeout,
            allow_redirects=False,
        )
        if response.status_code not in (301,302,303,307,308):
            return response
        location = response.headers.get('Location', '').strip()
        response.close()
        if not location:
            raise CodeUpdateError('GitHub 返回了缺少目标地址的跳转。')
        current = urljoin(current, location)
    raise CodeUpdateError('GitHub 请求重定向次数过多。')


def latest_commit(accelerators=None):
    repo = repository()
    branch_name = branch()
    accelerators = configured_accelerators(accelerators)
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'EPG-Console-CodeUpdater/1.0',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
    })
    api_url = f'https://api.github.com/repos/{repo}/commits/{branch_name}'
    try:
        payload = json.loads(_request_text(
            [api_url], accelerators, session, timeout=(5, 15),
        ))
        commit = str(payload.get('sha') or '').strip()
        if not re.fullmatch(r'[a-f0-9]{40}', commit):
            raise CodeUpdateError('GitHub 未返回有效的提交编号。')
        commit_info = payload.get('commit') or {}
        message = str((commit_info.get('message') or '').splitlines()[0])[:200]
        published_at = (
            (commit_info.get('committer') or {}).get('date')
            or (commit_info.get('author') or {}).get('date')
        )
        version = ''
        try:
            version = _request_text(
                [f'https://raw.githubusercontent.com/{repo}/{commit}/VERSION'],
                accelerators,
                session,
            ).strip()
        except CodeUpdateError:
            try:
                raw = json.loads(_request_text(
                    [f'https://api.github.com/repos/{repo}/contents/VERSION?ref={commit}'],
                    accelerators,
                    session,
                ))
                import base64
                version = base64.b64decode(raw.get('content') or '').decode('utf-8').strip()
            except Exception:
                version = ''
        changed = {
            str(row.get('filename') or '')
            for row in (payload.get('files') or [])
            if isinstance(row, dict)
        }
        requires_image = bool(changed & set(IMAGE_SENSITIVE)) if changed else None
        return {
            'repository': repo,
            'branch': branch_name,
            'mode': 'commit',
            'commit': commit,
            'version': version or None,
            'message': message,
            'published_at': published_at,
            'requires_image': requires_image,
            'archive_urls': [
                f'https://github.com/{repo}/archive/{commit}.tar.gz',
                f'https://codeload.github.com/{repo}/tar.gz/{commit}',
            ],
        }
    except (CodeUpdateError, ValueError, KeyError, TypeError):
        # Raw/archive endpoints can still work when api.github.com is blocked.
        try:
            version = _request_text(
                [f'https://raw.githubusercontent.com/{repo}/{branch_name}/VERSION'],
                accelerators,
                session,
            ).strip()
        except CodeUpdateError as exc:
            raise CodeUpdateError(str(exc)) from None
        if not version:
            raise CodeUpdateError('无法读取 GitHub 主分支版本号。')
        return {
            'repository': repo,
            'branch': branch_name,
            'mode': 'branch',
            'commit': None,
            'version': version,
            'message': 'GitHub API 不可用，按主分支最新版本检查。',
            'published_at': None,
            'requires_image': None,
            'archive_urls': [
                f'https://github.com/{repo}/archive/refs/heads/{branch_name}.tar.gz',
                f'https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch_name}',
            ],
        }


def _cache_path(directory=None):
    return Path(directory or data_dir()) / 'cache' / 'code-update.json'


def cached_latest(directory=None):
    value = _read_json(_cache_path(directory))
    return value if isinstance(value, dict) else None


def check_latest(force=False, root=None, directory=None, accelerators=None):
    cache = _cache_path(directory)
    cached = _read_json(cache)
    if (
        not force
        and cached
        and time.time() - float(cached.get('checked_ts') or 0) < CACHE_SECONDS
    ):
        return {**cached, 'cached': True}
    latest = latest_commit(accelerators)
    current = current_info(root)
    if latest.get('version'):
        relation = compare_versions(current['version'], latest['version'])
    elif latest.get('commit') and current.get('revision'):
        relation = 'different' if latest['commit'] != current['revision'] else 'same'
    else:
        relation = 'same'
    result = {
        'repository': latest.get('repository'),
        'branch': latest.get('branch'),
        'current': current,
        'latest': latest,
        'relation': relation,
        'update_available': relation in ('newer_available', 'different'),
        'requires_image': bool(latest.get('requires_image')),
        'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z'),
        'checked_ts': time.time(),
        'cached': False,
    }
    _write_json(cache, result)
    return result


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def extract_archive(archive_path, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    top = None
    files = 0
    total = 0
    try:
        with tarfile.open(archive_path, 'r:gz') as archive:
            for member in archive:
                raw_name = member.name.replace('\\', '/')
                if raw_name.startswith('/'):
                    raise CodeUpdateError('源码包包含绝对路径，已拒绝。')
                parts = [part for part in raw_name.split('/') if part not in ('', '.')]
                if not parts or any(part == '..' for part in parts):
                    raise CodeUpdateError('源码包包含越界路径，已拒绝。')
                if not (member.isdir() or member.isfile()):
                    raise CodeUpdateError('源码包包含符号链接或特殊文件，已拒绝。')
                if top is None:
                    top = parts[0]
                elif parts[0] != top:
                    raise CodeUpdateError('源码包顶层目录不一致，已拒绝。')
                target = destination / Path(*parts)
                resolved = target.resolve()
                if not resolved.is_relative_to(destination.resolve()):
                    raise CodeUpdateError('源码包路径超出目标目录，已拒绝。')
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if len(parts) == 1:
                    raise CodeUpdateError('源码包顶层路径必须是目录。')
                files += 1
                total += member.size
                if files > MAX_FILES or total > MAX_EXTRACTED_BYTES:
                    raise CodeUpdateError('源码包展开后超过文件数量或大小上限。')
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = archive.extractfile(member)
                if stream is None:
                    raise CodeUpdateError('源码包文件无法读取。')
                with open(target, 'wb') as output:
                    shutil.copyfileobj(stream, output)
                os.chmod(target, stat.S_IMODE(member.mode) or 0o644)
    except (tarfile.TarError, OSError) as exc:
        raise CodeUpdateError(f'源码包解压失败：{exc}') from None
    root = destination / top if top else None
    if root is None or not root.is_dir():
        raise CodeUpdateError('源码包缺少顶层目录。')
    return root


def _run_manage(root, args, directory=None, static_root=None, timeout=180):
    root = Path(root)
    environment = os.environ.copy()
    environment['PYTHONPATH'] = str(root)
    environment['DJANGO_SETTINGS_MODULE'] = 'epg.docker_settings'
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    environment['EPG_DATA_DIR'] = str(directory or data_dir())
    if static_root is not None:
        environment['EPG_STATIC_ROOT'] = str(static_root)
    else:
        environment.pop('EPG_STATIC_ROOT', None)
    try:
        return subprocess.run(
            [sys.executable, str(root / 'manage.py'), *args],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise CodeUpdateError(f'代码校验命令超时：manage.py {" ".join(args)}') from None


def _command_error(result, label):
    output = (result.stderr or result.stdout or '').strip()
    if output:
        output = re.sub(r'https?://[^\s\)]+', '[地址]', output)
        return f'{label}失败：{output[-700:]}'
    return f'{label}失败（退出码 {result.returncode}）。'


def _validate_stage(stage_root, root, latest):
    stage_root = Path(stage_root)
    root = Path(root)
    for relative in REQUIRED_FILES:
        if not (stage_root / relative).is_file():
            raise CodeUpdateError(f'源码包缺少必要文件：{relative}')
    version = _read_text(stage_root / 'VERSION')
    if latest.get('version') and version != latest['version']:
        raise CodeUpdateError(
            f'源码版本不一致：期望 {latest["version"]}，实际 {version or "未知"}。'
        )
    changed = []
    for relative in IMAGE_SENSITIVE:
        current = root / relative
        staged = stage_root / relative
        if not staged.is_file():
            raise CodeUpdateError(f'源码包缺少镜像依赖文件：{relative}')
        if not current.is_file() or _sha256(current) != _sha256(staged):
            changed.append(relative)
    if changed:
        raise CodeUpdateError(
            '本次更新修改了 Dockerfile 或依赖清单（' + '、'.join(changed) +
            '），无法只更新代码，请使用 Docker 镜像升级。'
        )
    return version


def _repo_files(root):
    root = Path(root)
    files = []
    for path in root.rglob('*'):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in ('staticfiles', '.git'):
            continue
        if '__pycache__' in relative.parts or path.suffix == '.pyc':
            continue
        if path.is_file() and not path.is_symlink():
            files.append(relative.as_posix())
    return sorted(files)


def _backup_app(root, directory, version):
    directory = Path(directory) / 'code-updates' / 'backups'
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    path = directory / f'code-{version}-{stamp}.tar.gz'
    root = Path(root)
    with tarfile.open(path, 'w:gz') as archive:
        for relative in _repo_files(root):
            source = root / relative
            archive.add(source, arcname=relative, recursive=False)
    return path


def _copy_file(source, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.name}.{os.getpid()}.tmp')
    try:
        shutil.copyfile(source, temporary)
        os.chmod(temporary, stat.S_IMODE(Path(source).stat().st_mode))
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _copy_stage(stage_root, root):
    copied = []
    for relative in _repo_files(stage_root):
        _copy_file(Path(stage_root) / relative, Path(root) / relative)
        copied.append(relative)
    return copied


def _restore_backup(backup_path, root, before_files):
    root = Path(root)
    before_files = set(before_files)
    temporary = Path(tempfile.mkdtemp(
        prefix='code-rollback-',
        dir=str(Path(backup_path).parent),
    ))
    try:
        with tarfile.open(backup_path, 'r:gz') as archive:
            archive.extractall(temporary, filter='data')
        for relative in _repo_files(temporary):
            _copy_file(temporary / relative, root / relative)
        for relative in _repo_files(root):
            if relative not in before_files:
                (root / relative).unlink(missing_ok=True)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _swap_static(new_root, target_root):
    new_root = Path(new_root)
    target_root = Path(target_root)
    old_root = target_root.with_name(f'.{target_root.name}.old-{os.getpid()}')
    shutil.rmtree(old_root, ignore_errors=True)
    moved = False
    if target_root.exists():
        os.replace(target_root, old_root)
        moved = True
    try:
        os.replace(new_root, target_root)
    except Exception:
        if moved and not target_root.exists():
            os.replace(old_root, target_root)
        raise
    shutil.rmtree(old_root, ignore_errors=True)


def _prune(directory, pattern, keep=3):
    directory = Path(directory)
    if not directory.is_dir():
        return
    paths = sorted(
        directory.glob(pattern),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for path in paths[keep:]:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def schedule_restart(delay=2.0):
    if os.getenv('EPG_CODE_UPDATE_RESTART', '1') != '1' or not is_container():
        return False
    code = (
        'import os,signal,time\n'
        'time.sleep(float(os.environ.get("EPG_RESTART_DELAY","2")))\n'
        'uid=os.getuid()\n'
        'for e in os.scandir("/proc"):\n'
        '    if not e.name.isdigit(): continue\n'
        '    try:\n'
        '        parts=[p for p in open(e.path+"/cmdline","rb").read().split(b"\\0") if p]\n'
        '        if (len(parts)>=3 and parts[1].endswith(b"docker/entrypoint.py")\n'
        '                and parts[2] in (b"all",b"web") and os.stat(e.path).st_uid==uid):\n'
        '            os.kill(int(e.name),signal.SIGTERM); break\n'
        '    except OSError: continue\n'
    )
    environment = os.environ.copy()
    environment['EPG_RESTART_DELAY'] = str(delay)
    try:
        subprocess.Popen(
            [sys.executable, '-c', code],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        return False
    return True


def apply_update(restart=True, root=None, directory=None, accelerators=None):
    root = Path(root or app_root())
    directory = Path(directory or data_dir())
    if not os.access(root, os.W_OK):
        raise CodeUpdateError(f'程序目录不可写：{root}')
    work = directory / 'code-updates'
    work.mkdir(parents=True, exist_ok=True)
    with open(work / 'update.lock', 'a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CodeUpdateError('已有代码升级正在执行，请稍后再试。') from None
        try:
            checked = check_latest(
                force=True, root=root, directory=directory, accelerators=accelerators,
            )
            if not checked['update_available']:
                if checked['relation'] == 'current_newer':
                    raise CodeUpdateError('当前代码版本高于 GitHub 主分支，无需升级。')
                raise CodeUpdateError('当前已经是最新代码。')
            if checked.get('requires_image'):
                raise CodeUpdateError('本次更新包含依赖或 Docker 层变更，请使用 Docker 镜像升级。')
            latest = checked['latest']
            before = current_info(root)
            archive_dir = work / 'archives'
            archive_dir.mkdir(parents=True, exist_ok=True)
            reference = latest.get('commit') or latest.get('version') or 'latest'
            archive_path = archive_dir / f'{reference}.tar.gz'
            session = requests.Session()
            session.headers['User-Agent'] = 'EPG-Console-CodeUpdater/1.0'
            _download_file(
                latest.get('archive_urls') or [], archive_path,
                configured_accelerators(accelerators), session,
            )
            stage_parent = work / f'stage-{os.getpid()}-{int(time.time())}'
            static_next = directory / f'.staticfiles-next-{os.getpid()}'
            shutil.rmtree(stage_parent, ignore_errors=True)
            shutil.rmtree(static_next, ignore_errors=True)
            backup_path = None
            before_files = _repo_files(root)
            previous_manifest = _read_json(root / '.code-update-files.json', {}) or {}
            previous_files = set(previous_manifest.get('files') or [])
            try:
                stage_root = extract_archive(archive_path, stage_parent)
                _validate_stage(stage_root, root, latest)
                for args, label in (
                    (['check'], 'Django 检查'),
                    (['makemigrations', '--check', '--dry-run'], '迁移一致性检查'),
                ):
                    result = _run_manage(stage_root, args, directory)
                    if result.returncode:
                        raise CodeUpdateError(_command_error(result, label))
                result = _run_manage(
                    stage_root, ['collectstatic', '--noinput'], directory,
                    static_root=static_next,
                )
                if result.returncode:
                    raise CodeUpdateError(_command_error(result, '收集静态资源'))
                if not (static_next / 'staticfiles.json').is_file():
                    fallback = stage_root / 'staticfiles'
                    if fallback.is_dir():
                        shutil.copytree(fallback, static_next, dirs_exist_ok=True)
                if not (static_next / 'staticfiles.json').is_file():
                    raise CodeUpdateError('静态资源收集未生成 manifest，已停止升级。')
                plan = _run_manage(stage_root, ['migrate', '--plan'], directory)
                if plan.returncode:
                    raise CodeUpdateError(_command_error(plan, '数据库迁移检查'))
                pending = 'No planned migration operations' not in (plan.stdout or '')
                if pending:
                    from .backups import backup_before_upgrade
                    backup_before_upgrade(directory)
                    result = _run_manage(stage_root, ['migrate', '--noinput'], directory)
                    if result.returncode:
                        raise CodeUpdateError(_command_error(result, '数据库迁移'))
                backup_path = _backup_app(root, directory, before['version'])
                _copy_stage(stage_root, root)
                installed_at = datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')
                _write_json(root / 'build-info.json', {
                    'revision': latest.get('commit') or '',
                    'built_at': installed_at,
                    'version': latest.get('version') or '',
                    'source': 'code-update',
                })
                _write_json(root / '.code-update.json', {
                    'version': latest.get('version') or '',
                    'commit': latest.get('commit') or '',
                    'repository': latest.get('repository') or repository(),
                    'branch': latest.get('branch') or branch(),
                    'installed_at': installed_at,
                    'archive_sha256': _sha256(archive_path),
                    'backup': str(backup_path),
                    'mode': latest.get('mode'),
                })
                files = _repo_files(stage_root)
                for relative in sorted(previous_files - set(files)):
                    if relative.startswith(('staticfiles/', '.git/')):
                        continue
                    target = (root / relative).resolve()
                    if not target.is_relative_to(root.resolve()):
                        continue
                    if target.is_file() and not target.is_symlink():
                        target.unlink(missing_ok=True)
                _write_json(root / '.code-update-files.json', {'files': files})
                check = _run_manage(
                    root, ['check'], directory, static_root=static_next,
                )
                if check.returncode:
                    raise CodeUpdateError(_command_error(check, '升级后检查'))
                _swap_static(static_next, directory / 'staticfiles')
            except Exception:
                if backup_path is not None and backup_path.is_file():
                    try:
                        _restore_backup(backup_path, root, before_files)
                    except Exception:
                        pass
                shutil.rmtree(static_next, ignore_errors=True)
                raise
            finally:
                shutil.rmtree(stage_parent, ignore_errors=True)
            after = current_info(root)
            result = {
                'ok': True,
                'version': after['version'],
                'previous_version': before['version'],
                'revision': after['revision'],
                'backup': str(backup_path),
                'restart_scheduled': schedule_restart() if restart else False,
            }
            try:
                _write_json(_cache_path(directory), {
                    'repository': latest.get('repository'),
                    'branch': latest.get('branch'),
                    'current': after,
                    'latest': latest,
                    'relation': 'same',
                    'update_available': False,
                    'requires_image': False,
                    'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00', 'Z'),
                    'checked_ts': time.time(),
                    'cached': False,
                })
                _prune(work / 'backups', 'code-*.tar.gz', keep=3)
                _prune(archive_dir, '*.tar.gz', keep=3)
                _prune(work, 'stage-*', keep=2)
            except OSError:
                pass
            return result
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
