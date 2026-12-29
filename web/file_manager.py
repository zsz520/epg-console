"""Safe file management for generated and operational data files.

The browser/API can only see the whitelisted directories below DATA_DIR.
Database files, secrets, restore state and symlinks are never exposed.
"""
import datetime
import os
import re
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

MAX_SCAN = 20000
MAX_DELETE = 500
MAX_PRUNE = 5000
MAX_PATH_DEPTH = 32
_EXTENSION_RE = re.compile(r'^\.[a-z0-9][a-z0-9._-]{0,20}$')


def _root():
    return Path(settings.DATA_DIR).resolve()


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
    if parts and parts[0] not in MANAGED_ROOTS:
        raise ValueError('该路径不在文件管理范围内。')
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
        relative = resolved.relative_to(root)
        if not relative.parts or relative.parts[0] not in MANAGED_ROOTS:
            raise ValueError('该路径不在文件管理范围内。')
    elif resolved != root:
        raise ValueError('路径超出文件管理范围。')
    return parts, candidate


def _mtime(path):
    stamp = path.lstat().st_mtime
    return timezone.localtime(
        datetime.datetime.fromtimestamp(stamp, tz=datetime.timezone.utc)
    )


def _file_record(path, root):
    info = path.lstat()
    relative = path.relative_to(root).as_posix()
    return {
        'name': path.name,
        'path': relative,
        'root': relative.split('/', 1)[0],
        'kind': 'file',
        'size': info.st_size,
        'mtime': info.st_mtime,
        'modified': _mtime(path),
        'extension': _extension(path.name),
    }


def _dir_record(path, root):
    relative = path.relative_to(root).as_posix()
    return {
        'name': path.name,
        'path': relative,
        'root': relative.split('/', 1)[0],
        'kind': 'dir',
        'mtime': path.lstat().st_mtime,
        'modified': _mtime(path),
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


def _root_summaries():
    root = _root()
    result = []
    for name, meta in MANAGED_ROOTS.items():
        path = root / name
        item = {
            'name': name,
            'path': name,
            'label': meta['label'],
            'description': meta['description'],
            'kind': 'dir',
            'exists': False,
            'file_count': 0,
            'size': 0,
            'modified': None,
            'truncated': False,
        }
        if path.is_symlink() or not path.is_dir():
            result.append(item)
            continue
        files, truncated = _scan_files(path, recursive=True, limit=MAX_SCAN)
        size = 0
        modified = None
        readable = 0
        for file in files:
            try:
                info = file.lstat()
                size += info.st_size
                stamp = _mtime(file)
                modified = stamp if modified is None or stamp > modified else modified
                readable += 1
            except OSError:
                continue
        item.update({
            'exists': True,
            'file_count': readable,
            'size': size,
            'modified': modified,
            'truncated': truncated,
        })
        result.append(item)
    return result


def managed_summary():
    roots = _root_summaries()
    return {
        'roots': roots,
        'files': sum(item['file_count'] for item in roots),
        'size': sum(item['size'] for item in roots),
        'truncated': any(item['truncated'] for item in roots),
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


def _breadcrumbs(parts):
    result = [{'name': '全部', 'path': ''}]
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
    root = _root()
    if not parts and not recursive:
        roots = _root_summaries()
        return {
            'path': '',
            'breadcrumbs': [],
            'directories': roots,
            'files': [],
            'total': 0,
            'truncated': any(item['truncated'] for item in roots),
            'summary': {
                'files': sum(item['file_count'] for item in roots),
                'size': sum(item['size'] for item in roots),
                'roots': len(roots),
            },
        }
    if parts:
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError('目录不存在。')
        starts = [directory]
    else:
        starts = [
            root / name for name in MANAGED_ROOTS
            if not (root / name).is_symlink() and (root / name).is_dir()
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
        for child in sorted(child_dirs, key=lambda item: item.name.casefold()):
            if query and query not in child.name.casefold():
                continue
            try:
                info = _dir_record(child, root)
                nested, partial = _scan_files(child, recursive=True, limit=5000)
                size = 0
                readable = 0
                for item in nested:
                    try:
                        size += item.lstat().st_size
                        readable += 1
                    except OSError:
                        continue
                info.update({
                    'file_count': readable,
                    'size': size,
                    'truncated': partial,
                })
                directories.append(info)
            except OSError:
                continue
    cutoff = (
        timezone.now() - datetime.timedelta(days=older)
        if older is not None else None
    )
    file_rows = []
    for file in source_files:
        relative = file.relative_to(root).as_posix()
        if query and query not in relative.casefold():
            continue
        if not _matches_extension(file, selected_extensions):
            continue
        try:
            if cutoff is not None and file.lstat().st_mtime >= cutoff.timestamp():
                continue
            file_rows.append(_file_record(file, root))
        except OSError:
            continue
    if sort == 'name':
        key = lambda item: (item['name'].casefold(), item['path'])
    elif sort == 'size':
        key = lambda item: (item['size'], item['path'])
    else:
        key = lambda item: (item['mtime'], item['path'])
    file_rows.sort(key=key, reverse=(order == 'desc'))
    return {
        'path': '/'.join(parts),
        'breadcrumbs': _breadcrumbs(parts),
        'directories': directories,
        'files': file_rows,
        'total': len(file_rows),
        'truncated': truncated,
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
        return '相关任务正在运行，暂不删除该目录中的文件。'
    if root_name == 'tasks':
        stem = Path(parts[-1]).name.split('.', 1)[0]
        if stem.isdigit() and any(task.pk == int(stem) for task in running):
            return '该任务的日志仍在写入。'
    return ''


def delete_files(paths, *, confirm=False, dry_run=False):
    if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= MAX_DELETE:
        raise ValueError(f'一次请选择 1–{MAX_DELETE} 个文件。')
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
            if path.is_symlink() or not path.is_file():
                skipped.append({'path': relative, 'reason': '文件不存在或不是普通文件。'})
                continue
            reason = _blocked_reason(parts, running)
            if reason:
                skipped.append({'path': relative, 'reason': reason})
                continue
            preview.append((parts, path, _file_record(path, root)))
        except OSError:
            skipped.append({'path': relative, 'reason': '无法读取文件信息。'})
    deleted_paths = []
    freed_bytes = 0
    if not dry_run:
        for parts, path, info in preview:
            try:
                resolved = path.resolve(strict=False)
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or not resolved.is_relative_to(root)
                ):
                    skipped.append({'path': info['path'], 'reason': '文件已不存在或不是普通文件。'})
                    continue
                path.unlink()
                deleted_paths.append(info['path'])
                freed_bytes += info['size']
            except FileNotFoundError:
                skipped.append({'path': info['path'], 'reason': '文件已不存在。'})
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
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('请选择一个存在的受管目录。')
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
        if not _matches_extension(file, selected_extensions):
            continue
        try:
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
