"""Admin file-management page for managed data files."""
from urllib.parse import urlencode

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse

from . import file_manager
from .pagination import paginate, same_page_url


PRUNE_SALT = 'epg-file-prune'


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


def center(site, request):
    site.require(request, 'web.view_runtimeconfig')
    can_change = request.user.has_perm('web.change_runtimeconfig')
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
                paths = request.POST.getlist('paths')
                result = file_manager.delete_files(
                    paths, confirm=True, dry_run=False,
                )
                messages.success(
                    request,
                    f"已删除 {result['deleted']} 个文件，释放 "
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
            else:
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
        'error': error,
        'prune_preview': prune_preview,
        'prune_token': prune_token,
        'prune_older': prune_older,
        'prune_keep': prune_keep,
        'prune_extensions': prune_extensions,
    }
    return TemplateResponse(request, 'console/files.html', context)
