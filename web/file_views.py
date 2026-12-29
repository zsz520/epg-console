"""Admin file-management pages for the EPG data directory."""
from urllib.parse import urlencode

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse

from . import file_manager
from .pagination import paginate, same_page_url


PRUNE_SALT = 'epg-file-prune'
SENSITIVE_DOWNLOAD_ROOTS = frozenset({'backups', 'sources', 'code-updates'})


def _filters(request):
    raw_older = (request.GET.get('older_than_days') or '').strip()
    raw_extensions = (request.GET.get('extensions') or '').strip()[:500]
    sort = (request.GET.get('sort') or 'mtime').strip()
    order = (request.GET.get('order') or 'desc').strip()
    return {
        'path': (request.GET.get('path') or '').strip(),
        'query': (request.GET.get('q') or '').strip()[:100],
        'recursive': (request.GET.get('recursive') or '').strip().lower()
        in ('1', 'true', 'on', 'yes'),
        'extensions': raw_extensions,
        'older_than_days': raw_older,
        'sort': sort if sort in ('name', 'size', 'mtime') else 'mtime',
        'order': order if order in ('asc', 'desc') else 'desc',
    }


def _return_url(request):
    return same_page_url(request)


def _parent_url(path):
    parent = path.rsplit('/', 1)[0] if '/' in path else ''
    url = reverse('admin:files')
    return url + ('?' + urlencode({'path': parent}) if parent else '')


def _edit_url(path):
    return reverse('admin:file-edit') + '?' + urlencode({'path': path})


def center(site, request):
    site.require(request, 'web.view_runtimeconfig')
    can_change = request.user.is_superuser
    error = ''
    prune_preview = None
    prune_token = ''
    prune_older = ''
    prune_keep = ''
    prune_extensions = ''
    if request.method == 'POST':
        if not can_change:
            raise PermissionDenied
        action = request.POST.get('action')
        try:
            if action == 'delete':
                result = file_manager.delete_paths(
                    request.POST.getlist('paths'),
                    confirm=True,
                    dry_run=False,
                    recursive=request.POST.get('delete_recursive') == '1',
                )
                messages.success(
                    request,
                    f"已删除 {result['deleted']} 项，释放 "
                    f"{result['freed_bytes']} 字节。",
                )
                return redirect(_return_url(request))
            if action == 'prune-preview':
                path = (request.POST.get('path') or '').strip()
                older = (request.POST.get('older_than_days') or '').strip()
                keep = (request.POST.get('keep_latest') or '').strip()
                extensions = (request.POST.get('extensions') or '').strip()[:500]
                prune_older, prune_keep, prune_extensions = older, keep, extensions
                prune_preview = file_manager.prune_files(
                    path,
                    older_than_days=older or None,
                    keep_latest=keep or None,
                    extensions=extensions,
                    dry_run=True,
                )
                prune_token = signing.dumps(
                    {
                        'path': path,
                        'older_than_days': older or None,
                        'keep_latest': keep or None,
                        'extensions': extensions,
                        'user': request.user.pk,
                    },
                    salt=PRUNE_SALT,
                    compress=True,
                )
            elif action == 'prune-apply':
                try:
                    data = signing.loads(
                        request.POST.get('token', ''),
                        salt=PRUNE_SALT,
                        max_age=900,
                    )
                except signing.BadSignature:
                    raise ValueError('清理凭证无效或已过期，请重新预览。') from None
                if data.get('user') != request.user.pk:
                    raise ValueError('清理凭证与当前账号不匹配。')
                result = file_manager.prune_files(
                    data.get('path', ''),
                    older_than_days=data.get('older_than_days'),
                    keep_latest=data.get('keep_latest'),
                    extensions=data.get('extensions'),
                    confirm=True,
                    dry_run=False,
                )
                messages.success(
                    request,
                    f"已清理 {result['deleted']} 个文件，释放 "
                    f"{result['freed_bytes']} 字节。",
                )
                return redirect(
                    reverse('admin:files') + (
                        '?' + urlencode({'path': result['path']})
                        if result['path'] else ''
                    )
                )
            if action == 'mkdir':
                parent = (request.POST.get('path') or '').strip()
                created = file_manager.create_directory(
                    parent, request.POST.get('name') or '',
                )
                messages.success(request, f"已创建目录：{created['path']}。")
                return redirect(_return_url(request))
            if action == 'rename':
                path = (request.POST.get('path') or '').strip()
                renamed = file_manager.rename_path(
                    path, request.POST.get('new_name') or '',
                )
                messages.success(request, f"已重命名为：{renamed['name']}。")
                return redirect(_parent_url(path))
            if action == 'upload':
                parent = (request.POST.get('path') or '').strip()
                files = request.FILES.getlist('files')
                uploaded = file_manager.upload_files(
                    parent,
                    files,
                    overwrite=request.POST.get('overwrite') == '1',
                )
                messages.success(request, f'已上传 {len(uploaded)} 个文件。')
                return redirect(_return_url(request))
            if action == 'create-file':
                parent = (request.POST.get('path') or '').strip()
                name = (request.POST.get('name') or '').strip()
                if (
                    not name or name in ('.', '..')
                    or '/' in name or '\\' in name
                    or len(name) > 200
                ):
                    raise ValueError('文件名无效。')
                target = (parent + '/' if parent else '') + name
                file_manager.write_text(target, '', create=True)
                return redirect(_edit_url(target))
            raise ValueError('文件操作无效。')
        except (ValueError, OSError) as exc:
            error = str(exc)[:500] or '文件操作失败。'
    elif request.method != 'GET':
        return redirect('admin:files')

    filters = _filters(request)
    if request.method == 'POST' and 'path' in request.POST:
        filters['path'] = (request.POST.get('path') or '').strip()
    try:
        listing = file_manager.list_directory(
            filters['path'],
            query=filters['query'],
            recursive=filters['recursive'],
            extensions=filters['extensions'],
            older_than_days=filters['older_than_days'] or None,
            sort=filters['sort'],
            order=filters['order'],
        )
    except (ValueError, OSError) as exc:
        error = error or str(exc)[:500]
        filters['path'] = ''
        listing = file_manager.list_directory(
            '', query=filters['query'], recursive=filters['recursive'],
            extensions=filters['extensions'],
            older_than_days=filters['older_than_days'] or None,
            sort=filters['sort'], order=filters['order'],
        )
    file_page = paginate(request, listing['files'], default=50)
    context = {
        **site.each_context(request),
        'title': '文件管理',
        'listing': listing,
        'file_page': file_page,
        'query': filters['query'],
        'extensions': filters['extensions'],
        'older_than_days': filters['older_than_days'],
        'recursive': filters['recursive'],
        'sort': filters['sort'],
        'order': filters['order'],
        'can_change': can_change,
        'can_sensitive': request.user.is_superuser,
        'error': error,
        'prune_preview': prune_preview,
        'prune_token': prune_token,
        'prune_older': prune_older,
        'prune_keep': prune_keep,
        'prune_extensions': prune_extensions,
        'rename_path': (request.GET.get('rename') or '').strip(),
    }
    return TemplateResponse(request, 'console/files.html', context)


def edit(site, request):
    site.require(request, 'web.view_runtimeconfig')
    can_change = request.user.is_superuser
    path = (request.GET.get('path') or request.POST.get('path') or '').strip()
    create = request.GET.get('create') == '1' or request.POST.get('create') == '1'
    error = ''
    if request.method == 'POST':
        if not can_change:
            raise PermissionDenied
        try:
            file_manager.write_text(
                path, request.POST.get('content', ''), create=create,
            )
            messages.success(request, '文件已保存。')
            return redirect(_parent_url(path))
        except (ValueError, OSError) as exc:
            error = str(exc)[:500] or '保存失败。'
    elif request.method != 'GET':
        return redirect('admin:files')
    try:
        file = file_manager.read_text(path, create=create)
    except (ValueError, OSError) as exc:
        file = None
        error = error or str(exc)[:500]
    return TemplateResponse(request, 'console/file_edit.html', {
        **site.each_context(request),
        'title': '编辑文件',
        'file': file,
        'path': path,
        'back_url': _parent_url(path),
        'create': create,
        'can_change': can_change,
        'error': error,
    })


def download(site, request):
    site.require(request, 'web.view_runtimeconfig')
    path = (request.GET.get('path') or '').strip()
    try:
        file = file_manager.download_path(path)
    except (ValueError, OSError):
        raise Http404 from None
    root_name = path.replace('\\', '/').split('/', 1)[0]
    if root_name in SENSITIVE_DOWNLOAD_ROOTS and not request.user.is_superuser:
        raise PermissionDenied
    response = FileResponse(
        file.open('rb'),
        as_attachment=True,
        filename=file.name,
        content_type='application/octet-stream',
    )
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
