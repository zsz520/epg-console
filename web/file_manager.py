"""Safe file management for the EPG data directory.

The complete data root is browsable. Known runtime, database, secret and
restore files are exposed as protected read-only entries and can never be
downloaded, edited, renamed or deleted through this module.
"""
import datetime
import os
import re
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.utils import timezone


MANAGED_ROOTS = {
    'download': {
        'label': '导出文件',
        'description': 'XML、XML.GZ 和 M3U 导出结果',
    },
    'logo': {
        'label': '本地台标',
        'description': '台标管理使用的本地图片',
    },
    'xmltv': {
        'label': 'XMLTV 快照',
        'description': 'XMLTV 源快照与保留库',
    },
    'tasks': {
        'label': '任务日志',
        'description': '任务执行日志与临时结果',
    },
    'backups': {
        'label': '完整备份',
        'description': '数据库、设置和文件完整备份',
    },
    'cache': {
        'label': '缓存',
        'description': '可重新生成的预览与简介缓存',
    },
    'source-previews': {
        'label': '预览缓存',
        'description': '来源预览临时结果',
    },
    'code-updates': {
        'label': '升级备份',
        'description': '代码升级产生的备份与缓存',
    },
    'sources': {
        'label': '来源脚本',
        'description': '自定义 Python 来源文件',
    },
}

PROTECTED_ROOTS = frozenset({
    'postgres', 'redis', 'staticfiles', 'restore-staging', '.git',
})
PROTECTED_ROOT_FILES = frozenset({
    'secret-key', 'admin-password.txt', 'initialized-v1',
    'worker-heartbeat', 'worker.lock', 'enqueue.lock', 'crawl.lock',
    'restore-pending.json', 'restore-journal.json', 'restore-failed.json',
})
TEXT_EXTENSIONS = frozenset({
    '', '.txt', '.xml', '.json', '.m3u', '.m3u8', '.log', '.py', '.md',
    '.csv', '.tsv', '.ini', '.yaml', '.yml', '.conf', '.cfg', '.html',
    '.css', '.js', '.sh', '.sql', '.toml',
})

MAX_SCAN = 20000
MAX_DELETE = 500
MAX_PRUNE = 5000
MAX_PATH_DEPTH = 32
MAX_EDIT_BYTES = 2 * 1024 * 1024
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_UPLOAD_TOTAL = 200 * 1024 * 1024
MAX_UPLOAD_FILES = 20
_EXTENSION_RE = re.compile(r'^\.[a-z0-9][a-z0-9._-]{0,20}$')


def _root():
    return Path(settings.DATA_DIR).resolve()


def _is_protected(parts):
    if not parts:
        return True
    first = parts[0]
    if first in PROTECTED_ROOTS or first in PROTECTED_ROOT_FILES:
        return True
    if first.startswith('epg.sqlite3') or first.startswith('restore-'):
        return True
    if parts[-1].endswith('.lock') or parts[-1] == 'worker-heartbeat':
        return True
    return False


def _extension(name):
    lower = name.casefold()
    for suffix in ('.xml.gz', '.tar.gz', '.json.gz', '.sqlite3', '.dump'):
        if lower.endswith(suffix):
            return suffix
    return Path(name).suffix.casefold()


def _extensions(value):
    if value is None or value == '':
        return []
    if isinstance(value, str):
        values = re.split(r'[\s,，;；]+', value.strip())
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        raise ValueError('文件扩展名格式无效。')
    result = []
    for raw in values:
        item = str(raw or '').strip().casefold()
        if not item:
            continue
        if not item.startswith('.'):
            item = '.' + item
        if not _EXTENSION_RE.fullmatch(item):
            raise ValueError('文件扩展名只能包含字母、数字、点和短横线。')
        if item not in result:
            result.append(item)
    if len(result) > 30:
        raise ValueError('一次最多筛选 30 种扩展名。')
    return result


def _matches_extension(path, extensions):
    if not extensions:
        return True
    lower = path.name.casefold()
    return any(lower.endswith(extension) for extension in extensions)


def _parts(value, *, allow_root=False):
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise ValueError('路径格式无效。')
    text = value.strip().replace('\\', '/')
    if len(text) > 1000 or any(ord(char) < 32 or char == '\x7f' for char in text):
        raise ValueError('路径格式无效。')
    if text.startswith('/'):
        raise ValueError('不允许使用绝对路径。')
    parts = []
    for part in text.split('/'):
        if part in ('', '.'):
            continue
        if part == '..' or len(part) > 255:
            raise ValueError('路径不能包含上级目录或超长名称。')
        parts.append(part)
    if len(parts) > MAX_PATH_DEPTH:
        raise ValueError('路径层级过深。')
    if not parts and not allow_root:
        raise ValueError('请选择文件或目录。')
    root = _root()
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('不允许访问符号链接。')
    candidate = root.joinpath(*parts)
    resolved = candidate.resolve(strict=False)
    if parts:
        if not resolved.is_relative_to(root) or resolved == root:
            raise ValueError('路径超出文件管理范围。')
    elif resolved != root:
        raise ValueError('路径超出文件管理范围。')
    return parts, candidate


def _safe_name(value):
    if not isinstance(value, str):
        raise ValueError('名称必须是字符串。')
    name = value.strip()
    if (
        not name or name in ('.', '..') or len(name) > 200
        or '/' in name or '\\' in name
        or any(ord(char) < 32 or char == '\x7f' for char in name)
    ):
        raise ValueError('名称无效，不能包含路径分隔符或控制字符。')
    return name


def _mtime(path):
    stamp = path.lstat().st_mtime
    return timezone.localtime(
        datetime.datetime.fromtimestamp(stamp, tz=datetime.timezone.utc)
    )


def _file_record(path, root):
    info = path.lstat()
    relative = path.relative_to(root).as_posix()
    parts = tuple(relative.split('/'))
    protected = _is_protected(parts)
    editable = not protected
    return {
        'name': path.name,
        'path': relative,
        'root': parts[0],
        'kind': 'file',
        'size': info.st_size,
        'mtime': info.st_mtime,
        'modified': _mtime(path),
        'extension': _extension(path.name),
        'protected': protected,
        'editable': editable,
        'deletable': editable,
        'text_editable': (
            editable
            and info.st_size <= MAX_EDIT_BYTES
            and _extension(path.name) in TEXT_EXTENSIONS
        ),
    }


def _dir_record(path, root):
    relative = path.relative_to(root).as_posix()
    parts = tuple(relative.split('/'))
    protected = _is_protected(parts)
    return {
        'name': path.name,
        'path': relative,
        'root': parts[0],
        'kind': 'dir',
        'mtime': path.lstat().st_mtime,
        'modified': _mtime(path),
        'protected': protected,
        'editable': not protected,
        'deletable': (not protected) and len(parts) > 1,
        'managed': parts[0] in MANAGED_ROOTS,
    }


def _scan_files(directory, *, recursive=True, limit=MAX_SCAN):
    files = []
    truncated = False
    pending = [directory]
    scanned = 0
    while pending and not truncated:
        current = pending.pop()
        try:
            entries = os.scandir(current)
        except OSError:
            continue
        with entries:
            for entry in entries:
                scanned += 1
                if scanned > limit:
                    truncated = True
                    break
                try:
                    if entry.is_symlink():
                        continue
                    path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        if recursive:
                            pending.append(path)
                    elif entry.is_file(follow_symlinks=False):
                        files.append(path)
                except OSError:
                    continue
    return files, truncated


def _scan_children(directory, *, limit=MAX_SCAN):
    directories = []
    files = []
    truncated = False
    try:
        entries = os.scandir(directory)
    except OSError:
        return directories, files, truncated
    scanned = 0
    with entries:
        for entry in entries:
            scanned += 1
            if scanned > limit:
                truncated = True
                break
            try:
                if entry.is_symlink():
                    continue
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    directories.append(path)
                elif entry.is_file(follow_symlinks=False):
                    files.append(path)
            except OSError:
                continue
    return directories, files, truncated


def _directory_stats(directory, *, limit=5000):
    files, truncated = _scan_files(directory, recursive=True, limit=limit)
    size = 0
    readable = 0
    for path in files:
        try:
            size += path.lstat().st_size
            readable += 1
        except OSError:
            continue
    return readable, size, truncated


def _root_entries():
    root = _root()
    directories, files, truncated = _scan_children(root)
    managed_order = {name: index for index, name in enumerate(MANAGED_ROOTS)}
    dir_rows = []
    for directory in directories:
        try:
            info = _dir_record(directory, root)
            meta = MANAGED_ROOTS.get(directory.name)
            if meta:
                info.update(
                    managed=True,
                    label=meta['label'],
                    description=meta['description'],
                )
            else:
                info.update(managed=False, description='')
            if info['editable']:
                count, size, partial = _directory_stats(
                    directory,
                    limit=MAX_SCAN if meta else 5000,
                )
                info.update(file_count=count, size=size, truncated=partial)
            else:
                info.update(
                    file_count=None,
                    size=None,
                    truncated=False,
                    description=info.get('description') or '受保护目录，只读浏览',
                )
            dir_rows.append(info)
        except OSError:
            continue
    dir_rows.sort(key=lambda item: (
        0 if item.get('managed') else 1,
        managed_order.get(item['name'], 999),
        item['name'].casefold(),
    ))
    file_rows = []
    for path in files:
        try:
            file_rows.append(_file_record(path, root))
        except OSError:
            continue
    file_rows.sort(key=lambda item: item['name'].casefold())
    summary = {
        'files': len(file_rows) + sum(
            item.get('file_count') or 0 for item in dir_rows
        ),
        'size': sum(item['size'] for item in file_rows) + sum(
            item.get('size') or 0 for item in dir_rows
        ),
        'roots': len(dir_rows),
        'root_files': len(file_rows),
    }
    return dir_rows, file_rows, truncated, summary


def managed_summary():
    dir_rows, file_rows, truncated, summary = _root_entries()
    return {
        'roots': [
            item for item in dir_rows if item['name'] in MANAGED_ROOTS
        ],
        'files': summary['files'],
        'size': summary['size'],
        'truncated': truncated or any(
            item.get('truncated') for item in dir_rows
        ),
    }


def _truthy(value):
    if isinstance(value, bool):
        return value
    return str(value or '').strip().lower() in ('1', 'true', 'on', 'yes')


def _bounded_int(value, default, minimum, maximum):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _breadcrumbs(parts):
    result = [{'name': '根目录', 'path': ''}]
    for index, part in enumerate(parts):
        result.append({
            'name': part,
            'path': '/'.join(parts[:index + 1]),
        })
    return result


def _validate_filters(older_than_days=None, keep_latest=None, extensions=None):
    if older_than_days in (None, ''):
        older = None
    else:
        try:
            older = int(older_than_days)
        except (TypeError, ValueError):
            raise ValueError('天数必须是 0–3650 的整数。') from None
        if not 0 <= older <= 3650:
            raise ValueError('天数必须是 0–3650 的整数。')
    if keep_latest in (None, ''):
        keep = None
    else:
        try:
            keep = int(keep_latest)
        except (TypeError, ValueError):
            raise ValueError('保留数量必须是 0–100000 的整数。') from None
        if not 0 <= keep <= 100000:
            raise ValueError('保留数量必须是 0–100000 的整数。')
    return older, keep, _extensions(extensions)


def _filter_file_rows(rows, *, query='', extensions=None, cutoff=None):
    result = []
    for row in rows:
        if query and query not in row['path'].casefold():
            continue
        if extensions and not any(
            row['name'].casefold().endswith(extension)
            for extension in extensions
        ):
            continue
        if cutoff is not None and row['mtime'] >= cutoff.timestamp():
            continue
        result.append(row)
    return result


def list_directory(
    path='', *, query='', recursive=False, extensions=None,
    older_than_days=None, sort='mtime', order='desc',
):
    parts, directory = _parts(path, allow_root=True)
    query = str(query or '').strip().casefold()[:100]
    older, _keep, selected_extensions = _validate_filters(
        older_than_days=older_than_days,
        extensions=extensions,
    )
    sort = sort if sort in ('name', 'size', 'mtime') else 'mtime'
    order = order if order in ('asc', 'desc') else 'desc'
    cutoff = (
        timezone.now() - datetime.timedelta(days=older)
        if older is not None else None
    )
    root = _root()
    if not parts and not recursive:
        directories, files, truncated, summary = _root_entries()
        if query:
            directories = [
                item for item in directories
                if query in item['name'].casefold()
                or query in str(item.get('label') or '').casefold()
            ]
            files = [
                item for item in files
                if query in item['name'].casefold()
            ]
        files = _filter_file_rows(
            files,
            query='',
            extensions=selected_extensions,
            cutoff=cutoff,
        )
        files.sort(
            key=lambda item: (
                item['name'].casefold() if sort == 'name'
                else item['size'] if sort == 'size'
                else item['mtime'],
                item['path'],
            ),
            reverse=(order == 'desc'),
        )
        return {
            'path': '',
            'breadcrumbs': [{'name': '根目录', 'path': ''}],
            'directories': directories,
            'files': files,
            'total': len(files),
            'directory_count': len(directories),
            'truncated': truncated,
            'summary': summary,
            'editable': False,
            'protected': False,
        }
    if parts:
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('目录不存在。')
        starts = [directory]
    else:
        starts = [
            root / name for name in MANAGED_ROOTS
            if not (root / name).is_symlink() and (root / name).is_dir()
            and not _is_protected((name,))
        ]
    directories = []
    source_files = []
    truncated = False
    if recursive:
        for start in starts:
            found, partial = _scan_files(start, recursive=True, limit=MAX_SCAN)
            source_files.extend(found)
            truncated = truncated or partial
    else:
        child_dirs, source_files, truncated = _scan_children(directory)
        for child in child_dirs:
            if query and query not in child.name.casefold():
                continue
            try:
                info = _dir_record(child, root)
                if info['editable']:
                    count, size, partial = _directory_stats(child, limit=5000)
                    info.update(file_count=count, size=size, truncated=partial)
                else:
                    info.update(file_count=None, size=None, truncated=False)
                directories.append(info)
            except OSError:
                continue
        directories.sort(key=lambda item: item['name'].casefold())
    file_rows = []
    for file in source_files:
        try:
            file_rows.append(_file_record(file, root))
        except OSError:
            continue
    file_rows = _filter_file_rows(
        file_rows,
        query=query if recursive else '',
        extensions=selected_extensions,
        cutoff=cutoff,
    )
    file_rows.sort(
        key=lambda item: (
            item['name'].casefold() if sort == 'name'
            else item['size'] if sort == 'size'
            else item['mtime'],
            item['path'],
        ),
        reverse=(order == 'desc'),
    )
    protected = _is_protected(tuple(parts))
    return {
        'path': '/'.join(parts),
        'breadcrumbs': _breadcrumbs(parts),
        'directories': directories,
        'files': file_rows,
        'total': len(file_rows),
        'directory_count': len(directories),
        'truncated': truncated,
        'editable': bool(parts) and not protected,
        'protected': protected,
    }


def query_directory(params, *, default_limit=100, max_limit=200):
    """Return a paginated listing for AI/debug API requests."""
    get = params.get
    path = get('path', '')
    query = get('q', get('query', ''))
    recursive = _truthy(get('recursive', False))
    extensions = get('extensions', get('extension', ''))
    older = get('older_than_days')
    sort = str(get('sort', 'mtime') or 'mtime')
    order = str(get('order', 'desc') or 'desc')
    limit = _bounded_int(get('limit'), default_limit, 1, max_limit)
    offset = _bounded_int(get('offset'), 0, 0, 100000)
    listing = list_directory(
        path,
        query=query,
        recursive=recursive,
        extensions=extensions,
        older_than_days=older if older not in (None, '') else None,
        sort=sort,
        order=order,
    )
    files = listing.pop('files')
    summary = listing.get('summary')
    if summary is None:
        full = managed_summary()
        summary = {
            'files': full['files'],
            'size': full['size'],
            'roots': len(full['roots']),
        }
    return {
        **listing,
        'summary': summary,
        'count': len(files),
        'limit': limit,
        'offset': offset,
        'results': files[offset:offset + limit],
    }


def _running_tasks():
    from .models import Task
    return list(Task.objects.filter(status='running').only('pk', 'kind'))


def _blocked_reason(parts, running=None):
    running = _running_tasks() if running is None else running
    kinds = {task.kind for task in running}
    root_name = parts[0]
    blocked = {
        'download': {'xml', 'push'},
        'logo': {'logo'},
        'xmltv': {'xmltv'},
        'backups': {'backup', 'restore'},
        'sources': {'epg', 'epg_override', 'retry', 'catalog', 'xmltv'},
        'cache': {'epg', 'epg_override', 'retry', 'catalog', 'xmltv'},
        'code-updates': {'restore'},
    }
    if kinds & blocked.get(root_name, set()):
        return '相关任务正在运行，暂不修改该目录中的文件。'
    if root_name == 'tasks':
        stem = Path(parts[-1]).name.split('.', 1)[0]
        if stem.isdigit() and any(task.pk == int(stem) for task in running):
            return '该任务的日志仍在写入。'
    return ''


def _check_blocked(parts):
    reason = _blocked_reason(parts)
    if reason:
        raise ValueError(reason)


def _editable_target(path, *, allow_root=False):
    parts, candidate = _parts(path, allow_root=allow_root)
    if _is_protected(parts):
        raise ValueError('该路径受保护，只读。')
    return parts, candidate


def _writable_directory(path):
    parts, directory = _parts(path, allow_root=False)
    if _is_protected(parts):
        raise ValueError('该路径受保护，只读。')
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('目标目录不存在。')
    return parts, directory


def _contains_protected(directory):
    root = _root()
    for current, dirnames, filenames in os.walk(
        directory, topdown=True, followlinks=False
    ):
        dirnames[:] = [
            name for name in dirnames
            if not (Path(current) / name).is_symlink()
        ]
        for name in filenames:
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            if _is_protected(tuple(relative.split('/'))):
                return True
    return False


def _contains_running_task_file(directory, running):
    if not running or directory.parts[-1] != 'tasks':
        return False
    ids = {task.pk for task in running}
    for _current, _directories, filenames in os.walk(
        directory, topdown=True, followlinks=False
    ):
        for name in filenames:
            stem = name.split('.', 1)[0]
            if stem.isdigit() and int(stem) in ids:
                return True
    return False


def read_text(path, *, create=False):
    parts, file = _parts(path, allow_root=False)
    if _is_protected(parts):
        raise ValueError('该路径受保护，只读。')
    if file.exists():
        if file.is_symlink() or not file.is_file():
            raise ValueError('不是可读取的普通文件。')
        size = file.stat().st_size
        if size > MAX_EDIT_BYTES:
            raise ValueError('文件超过 2 MiB，不能在线编辑。')
        raw = file.read_bytes()
        if b'\x00' in raw:
            raise ValueError('二进制文件不支持文本编辑。')
        try:
            content = raw.decode('utf-8')
        except UnicodeDecodeError:
            raise ValueError('文件不是 UTF-8 文本，不能在线编辑。') from None
        return {
            **_file_record(file, _root()),
            'content': content,
            'exists': True,
        }
    if not create:
        raise ValueError('文件不存在。')
    if len(parts) < 2:
        raise ValueError('请在受管目录内新建文件。')
    parent_parts = tuple(parts[:-1])
    parent = _root().joinpath(*parent_parts)
    if parent.is_symlink() or not parent.is_dir() or _is_protected(parent_parts):
        raise ValueError('目标目录不存在或不可写。')
    return {
        'name': parts[-1],
        'path': '/'.join(parts),
        'kind': 'file',
        'size': 0,
        'modified': None,
        'extension': _extension(parts[-1]),
        'protected': False,
        'editable': True,
        'text_editable': True,
        'content': '',
        'exists': False,
    }


def write_text(path, content, *, create=False):
    if not isinstance(content, str):
        raise ValueError('文件内容必须是文本。')
    encoded = content.encode('utf-8')
    if len(encoded) > MAX_EDIT_BYTES:
        raise ValueError('文件内容超过 2 MiB 上限。')
    parts, file = _parts(path, allow_root=False)
    if _is_protected(parts):
        raise ValueError('该路径受保护，只读。')
    _check_blocked(parts)
    if file.exists():
        if file.is_symlink() or not file.is_file():
            raise ValueError('目标不是普通文件。')
        mode = file.stat().st_mode & 0o777
    else:
        if not create:
            raise ValueError('文件不存在。')
        if len(parts) < 2:
            raise ValueError('请在受管目录内新建文件。')
        parent_parts = tuple(parts[:-1])
        parent = _root().joinpath(*parent_parts)
        if parent.is_symlink() or not parent.is_dir() or _is_protected(parent_parts):
            raise ValueError('目标目录不存在或不可写。')
        mode = 0o644
    temporary = file.with_name(f'.{file.name}.{uuid.uuid4().hex}.tmp')
    try:
        with open(temporary, 'xb') as stream:
            stream.write(encoded)
        os.chmod(temporary, mode)
        os.replace(temporary, file)
    finally:
        temporary.unlink(missing_ok=True)
    return _file_record(file, _root())


def create_directory(parent_path, name):
    parent_parts, parent = _writable_directory(parent_path)
    parent_parts = tuple(parent_parts)
    name = _safe_name(name)
    target = parent / name
    target_parts = parent_parts + (name,)
    if _is_protected(target_parts):
        raise ValueError('该名称受保护，不能创建。')
    if target.exists() or target.is_symlink():
        raise ValueError('同名文件或目录已存在。')
    _check_blocked(target_parts)
    target.mkdir(mode=0o755)
    return _dir_record(target, _root())


def rename_path(path, new_name):
    parts, source = _parts(path, allow_root=False)
    if _is_protected(parts):
        raise ValueError('该路径受保护，只读。')
    if source.is_symlink() or not source.exists():
        raise ValueError('目标不存在。')
    if source.is_dir() and len(parts) == 1:
        raise ValueError('顶层目录不能重命名。')
    _check_blocked(parts)
    name = _safe_name(new_name)
    target = source.with_name(name)
    target_parts = tuple(parts[:-1]) + (name,)
    if _is_protected(target_parts):
        raise ValueError('目标名称受保护。')
    if target.exists() or target.is_symlink():
        raise ValueError('同名文件或目录已存在。')
    source.rename(target)
    return (
        _dir_record(target, _root()) if target.is_dir()
        else _file_record(target, _root())
    )


def upload_files(directory_path, files, *, overwrite=False):
    parent_parts, parent = _writable_directory(directory_path)
    parent_parts = tuple(parent_parts)
    files = list(files)
    if not 1 <= len(files) <= MAX_UPLOAD_FILES:
        raise ValueError(f'一次请选择 1–{MAX_UPLOAD_FILES} 个文件。')
    names = []
    for upload in files:
        name = _safe_name(getattr(upload, 'name', ''))
        if name in names:
            raise ValueError(f'上传列表中存在重名文件：{name}')
        names.append(name)
    targets = []
    total_expected = 0
    for upload, name in zip(files, names):
        target = parent / name
        target_parts = parent_parts + (name,)
        if _is_protected(target_parts):
            raise ValueError(f'{name} 属于受保护文件，不能覆盖。')
        if target.is_symlink() or target.is_dir():
            raise ValueError(f'{name} 与现有目录或符号链接冲突。')
        if target.exists() and not overwrite:
            raise ValueError(f'{name} 已存在，请勾选覆盖同名文件。')
        size = getattr(upload, 'size', None)
        if size is not None:
            if size > MAX_UPLOAD_BYTES:
                raise ValueError(f'{name} 超过单文件 50 MiB 上限。')
            total_expected += int(size)
        _check_blocked(target_parts)
        targets.append((upload, name, target))
    if total_expected > MAX_UPLOAD_TOTAL:
        raise ValueError('本次上传总大小超过 200 MiB 上限。')
    temporary_files = []
    written = 0
    try:
        for upload, name, target in targets:
            temporary = parent / f'.{name}.{uuid.uuid4().hex}.part'
            temporary_files.append((temporary, target))
            count = 0
            with open(temporary, 'xb') as stream:
                if hasattr(upload, 'chunks'):
                    chunks = upload.chunks()
                else:
                    chunks = [upload.read()]
                for chunk in chunks:
                    count += len(chunk)
                    written += len(chunk)
                    if count > MAX_UPLOAD_BYTES:
                        raise ValueError(f'{name} 超过单文件 50 MiB 上限。')
                    if written > MAX_UPLOAD_TOTAL:
                        raise ValueError('本次上传总大小超过 200 MiB 上限。')
                    stream.write(chunk)
        for temporary, target in temporary_files:
            os.replace(temporary, target)
        temporary_files.clear()
    finally:
        for temporary, _target in temporary_files:
            temporary.unlink(missing_ok=True)
    return [_file_record(target, _root()) for _upload, _name, target in targets]


def download_path(path):
    parts, file = _parts(path, allow_root=False)
    if _is_protected(parts):
        raise ValueError('该路径受保护，不能下载。')
    if file.is_symlink() or not file.is_file():
        raise ValueError('文件不存在。')
    resolved = file.resolve(strict=False)
    if not resolved.is_relative_to(_root()):
        raise ValueError('路径超出文件管理范围。')
    return file


def delete_paths(paths, *, confirm=False, dry_run=False, recursive=False):
    if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= MAX_DELETE:
        raise ValueError(f'一次请选择 1–{MAX_DELETE} 个文件或目录。')
    if not dry_run and confirm is not True:
        raise ValueError('删除文件需要明确传入 confirm: true。')
    root = _root()
    targets = []
    seen = set()
    for raw in paths:
        parts, path = _parts(raw, allow_root=False)
        key = '/'.join(parts)
        if key not in seen:
            seen.add(key)
            targets.append((parts, path))
    running = _running_tasks()
    preview = []
    skipped = []
    for parts, path in targets:
        relative = '/'.join(parts)
        try:
            if _is_protected(parts):
                skipped.append({'path': relative, 'reason': '该路径受保护，只读。'})
                continue
            if path.is_symlink() or not path.exists():
                skipped.append({'path': relative, 'reason': '文件或目录不存在。'})
                continue
            reason = _blocked_reason(parts, running)
            if reason:
                skipped.append({'path': relative, 'reason': reason})
                continue
            if path.is_dir():
                if len(parts) == 1:
                    skipped.append({'path': relative, 'reason': '顶层目录不能删除。'})
                    continue
                if recursive:
                    if _contains_protected(path):
                        skipped.append({'path': relative, 'reason': '目录内包含受保护文件。'})
                        continue
                    if _contains_running_task_file(path, running):
                        skipped.append({'path': relative, 'reason': '目录内包含运行中的任务文件。'})
                        continue
                    count, size, truncated = _directory_stats(path, limit=MAX_SCAN)
                    info = {
                        **_dir_record(path, root),
                        'file_count': count,
                        'size': size,
                        'truncated': truncated,
                    }
                else:
                    try:
                        nonempty = next(path.iterdir(), None) is not None
                    except OSError:
                        nonempty = True
                    if nonempty:
                        skipped.append({
                            'path': relative,
                            'reason': '目录不为空；递归删除需明确选择递归。',
                        })
                        continue
                    info = {**_dir_record(path, root), 'file_count': 0, 'size': 0}
                preview.append((parts, path, info))
            elif path.is_file():
                preview.append((parts, path, _file_record(path, root)))
            else:
                skipped.append({'path': relative, 'reason': '不是普通文件或目录。'})
        except OSError:
            skipped.append({'path': relative, 'reason': '无法读取文件信息。'})
    deleted_paths = []
    freed_bytes = 0
    if not dry_run:
        for parts, path, info in preview:
            try:
                resolved = path.resolve(strict=False)
                if path.is_symlink() or not resolved.is_relative_to(root):
                    skipped.append({'path': info['path'], 'reason': '路径已变化或包含符号链接。'})
                    continue
                if path.is_dir():
                    if recursive:
                        shutil.rmtree(path)
                        freed_bytes += int(info.get('size') or 0)
                    else:
                        path.rmdir()
                    deleted_paths.append(info['path'])
                elif path.is_file():
                    path.unlink()
                    freed_bytes += info['size']
                    deleted_paths.append(info['path'])
            except FileNotFoundError:
                skipped.append({'path': info['path'], 'reason': '文件或目录已不存在。'})
            except OSError:
                skipped.append({'path': info['path'], 'reason': '删除失败，请检查文件权限。'})
    return {
        'ok': True,
        'dry_run': bool(dry_run),
        'matched': len(preview),
        'deleted': len(deleted_paths),
        'freed_bytes': freed_bytes,
        'deleted_paths': deleted_paths,
        'files': [info for _parts_, _path, info in preview],
        'skipped': skipped,
    }


def delete_files(paths, *, confirm=False, dry_run=False):
    return delete_paths(paths, confirm=confirm, dry_run=dry_run, recursive=False)


def _remove_empty_dirs(start):
    removed = 0
    for current, _directories, _files in os.walk(
        start, topdown=False, followlinks=False
    ):
        path = Path(current)
        if path == start or path.is_symlink():
            continue
        try:
            path.rmdir()
            removed += 1
        except OSError:
            continue
    return removed


def prune_files(
    path, *, older_than_days=None, keep_latest=None, extensions=None,
    limit=1000, dry_run=False, confirm=False, remove_empty_dirs=True,
):
    parts, directory = _parts(path, allow_root=False)
    if _is_protected(parts):
        raise ValueError('该路径受保护，只读。')
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('请选择一个存在的目录。')
    older, keep, selected_extensions = _validate_filters(
        older_than_days=older_than_days,
        keep_latest=keep_latest,
        extensions=extensions,
    )
    if older is None and keep is None:
        raise ValueError('请至少填写保留天数或保留最新数量之一。')
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        raise ValueError(f'每批数量必须是 1–{MAX_PRUNE} 的整数。') from None
    if not 1 <= limit <= MAX_PRUNE:
        raise ValueError(f'每批数量必须是 1–{MAX_PRUNE} 的整数。')
    if not dry_run and confirm is not True:
        raise ValueError('清理文件需要明确传入 confirm: true。')
    root = _root()
    source_files, truncated = _scan_files(
        directory, recursive=True, limit=MAX_SCAN
    )
    cutoff = (
        timezone.now() - datetime.timedelta(days=older)
        if older is not None else None
    )
    candidates = []
    for file in source_files:
        try:
            relative = file.relative_to(root).as_posix()
            file_parts = tuple(relative.split('/'))
            if _is_protected(file_parts):
                continue
            if not _matches_extension(file, selected_extensions):
                continue
            if cutoff is not None and file.lstat().st_mtime >= cutoff.timestamp():
                continue
            candidates.append(_file_record(file, root))
        except OSError:
            continue
    candidates.sort(key=lambda item: (item['mtime'], item['path']), reverse=True)
    if keep is not None:
        candidates = candidates[keep:]
    candidates.sort(key=lambda item: (item['mtime'], item['path']))
    matched = len(candidates)
    selected = candidates[:limit]
    running = _running_tasks()
    preview = []
    skipped = []
    for info in selected:
        file_parts = tuple(info['path'].split('/'))
        reason = _blocked_reason(file_parts, running)
        if reason:
            skipped.append({'path': info['path'], 'reason': reason})
        else:
            preview.append(info)
    deleted_paths = []
    freed_bytes = 0
    if not dry_run:
        for info in preview:
            file = root / info['path']
            try:
                resolved = file.resolve(strict=False)
                if (
                    file.is_symlink()
                    or not file.is_file()
                    or not resolved.is_relative_to(root)
                ):
                    skipped.append({'path': info['path'], 'reason': '文件已不存在或不是普通文件。'})
                    continue
                file.unlink()
                deleted_paths.append(info['path'])
                freed_bytes += info['size']
            except FileNotFoundError:
                skipped.append({'path': info['path'], 'reason': '文件已不存在。'})
            except OSError:
                skipped.append({'path': info['path'], 'reason': '删除失败，请检查文件权限。'})
    removed_dirs = (
        _remove_empty_dirs(directory)
        if not dry_run and remove_empty_dirs else 0
    )
    return {
        'ok': True,
        'dry_run': bool(dry_run),
        'path': '/'.join(parts),
        'matched': matched,
        'planned': len(preview),
        'deleted': len(deleted_paths),
        'freed_bytes': freed_bytes,
        'deleted_paths': deleted_paths,
        'files': preview,
        'skipped': skipped,
        'truncated': truncated,
        'removed_dirs': removed_dirs,
    }
