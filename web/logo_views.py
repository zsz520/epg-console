from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.views.decorators.http import require_POST

from .models import Channel, LogoMapping


def base_url(request):
    from .options import request_options
    from .site_context import public_base
    return public_base(request_options(request)['public_base_url']) or request.build_absolute_uri('/').rstrip('/')


@require_POST
def single(request):
    if not request.user.is_active or not request.user.is_staff or not request.user.has_perm('web.change_channel'):
        raise PermissionDenied
    from .logos import store, upload
    try:
        name = request.POST.get('channel_name','').strip()[:100]
        pk = request.POST.get('channel_pk','')
        if pk and not pk.isdecimal():
            raise ValueError('频道 ID 无效，请刷新编辑页面。')
        if not name and pk:
            name = Channel.objects.filter(pk=pk).values_list('name',flat=True).first() or ''
        if 'file' in request.FILES:
            url = upload(request.FILES['file'], base_url(request), name, pk or None)
            return JsonResponse({'url':url,'message':'台标已上传，请保存频道。'})
        url, downloaded = store(request.POST.get('url',''), base_url(request), name, pk or None)
        return JsonResponse({'url':url,'message':'台标已转存，请保存频道。' if downloaded else '台标已在本地，请保存频道。'})
    except ValueError as exc:
        return JsonResponse({'error':str(exc)},status=400)
    except OSError:
        return JsonResponse({'error':'无法写入 data/logo，请检查目录权限或磁盘空间。'},status=400)


def bulk(site, request):
    site.require(request, 'web.change_channel','web.add_task','web.view_task')
    if request.method == 'POST':
        from .tasks import enqueue
        from .options import request_options
        ids = list(Channel.objects.order_by('pk').values_list('pk',flat=True))
        mapping_ids = list(
            LogoMapping.objects.order_by('pk').values_list('pk', flat=True)
        )
        default_logo = (request_options(request).get('diyp_default_logo') or '').strip()
        params = {
            'channel_ids':ids,
            'mapping_ids':mapping_ids,
            'base':base_url(request),
        }
        if default_logo:
            params['default_logo'] = default_logo
        task, _ = enqueue('logo',user=request.user,params=params)
        return redirect('admin:operation-detail',pk=task.pk)
    if request.method != 'GET':
        from django.http import HttpResponseNotAllowed
        return HttpResponseNotAllowed(['GET','POST'])
    channel_count = Channel.objects.count()
    mapping_count = LogoMapping.objects.count()
    from .options import request_options
    has_default = bool((request_options(request).get('diyp_default_logo') or '').strip())
    return TemplateResponse(request,'console/logo_transfer.html',{
        **site.each_context(request),'title':'转存全部台标',
        'count':channel_count + mapping_count + (1 if has_default else 0),
        'channel_count':channel_count,
        'mapping_count':mapping_count,
        'has_default':has_default,
        'base':base_url(request),
    })
