import datetime
from django import forms
from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Avg, Count, Max, Q, Sum
from django.http import HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.utils import timezone

from .models import (
    Channel,
    PublicAccessStat,
    SourceHealth,
    WebAccessLog,
    XmltvFeed,
)
from .observability import CATEGORIES
from .options import options
from .pagination import paginate, same_page_url
from .public_stats import OTHER_DATE
from .public_status import sparse_programmes


def gate(request, permission, methods=('GET', 'HEAD')):
    if not request.user.is_active or not request.user.is_staff or not request.user.has_perm(permission):
        raise PermissionDenied
    return request.method in methods


class AccessFilter(forms.Form):
    q = forms.CharField(label='路径 / 用户 / IP', required=False, max_length=100,
                        widget=forms.TextInput(attrs={'placeholder':'搜索访问记录'}))
    method = forms.ChoiceField(label='请求方式', required=False,
        choices=[('','全部')]+[(m,m) for m in ('GET','POST','HEAD','PUT','PATCH','DELETE','OPTIONS')])
    status = forms.ChoiceField(label='响应状态', required=False,
        choices=[('','全部'),('200','2xx 成功'),('300','3xx 跳转'),('400','4xx 请求错误'),('500','5xx 服务错误')])
    day = forms.DateField(label='日期', required=False, widget=forms.DateInput(attrs={'type':'date'}))


def access_logs(site, request):
    if not gate(request, 'web.view_webaccesslog'):
        return HttpResponseNotAllowed(['GET','HEAD'])
    from .access_log_buffer import flush_now
    flush_now()
    form = AccessFilter(request.GET)
    records = WebAccessLog.objects.all()
    if form.is_valid():
        query = form.cleaned_data['q']
        if query:
            records = records.filter(Q(path__icontains=query)|Q(username__icontains=query)|Q(ip__icontains=query))
        if form.cleaned_data['method']:
            records = records.filter(method=form.cleaned_data['method'])
        if form.cleaned_data['status']:
            status = int(form.cleaned_data['status'])
            records = records.filter(status__gte=status, status__lt=status+100)
        if form.cleaned_data['day']:
            records = records.filter(created_at__date=form.cleaned_data['day'])
    else:
        records = records.none()
    today_date = timezone.localdate()
    today = WebAccessLog.objects.filter(created_at__date=today_date).aggregate(
        total=Count('pk'), errors=Count('pk',filter=Q(status__gte=400)),
        server_errors=Count('pk',filter=Q(status__gte=500)), average=Avg('duration_ms'))
    stats_day = today_date
    if form.is_valid() and form.cleaned_data['day']:
        stats_day = form.cleaned_data['day']
    response = TemplateResponse(request,'console/access_logs.html',{
        **site.each_context(request), 'title':'访问日志', 'form':form,
        'page':paginate(request, records),
        'today':today, 'enabled':options()['access_log_enabled'],
        'stats_day':stats_day,
        'public_access':_public_access_overview(stats_day),
    })
    response['Cache-Control']='private, no-store'
    return response


def _public_access_overview(day):
    queryset = PublicAccessStat.objects.filter(day=day)

    def metric(values):
        requests = int(values.get('requests') or 0)
        hits = int(values.get('hits') or 0)
        duration = int(values.get('duration_total') or 0)
        return {
            'requests': requests,
            'hits': hits,
            'misses': max(0, requests - hits),
            'hit_rate': (hits * 100 / requests) if requests else 0,
            'average_ms': (duration / requests) if requests else 0,
            'duration_total': duration,
            'max_duration_ms': int(values.get('max_duration') or 0),
            'errors': int(values.get('errors') or 0),
            'server_errors': int(values.get('server_errors') or 0),
        }

    endpoint_rows = {
        row['endpoint']: row
        for row in queryset.values('endpoint').annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
            duration_total=Sum('duration_total_ms'),
            max_duration=Max('duration_max_ms'),
            errors=Sum('request_count', filter=Q(status__gte=400)),
            server_errors=Sum('request_count', filter=Q(status__gte=500)),
        )
    }
    by_endpoint = {
        'diyp': metric(endpoint_rows.get('diyp', {})),
        'icon': metric(endpoint_rows.get('icon', {})),
    }
    total_values = {
        key: sum(row.get(key) or 0 for row in endpoint_rows.values())
        for key in (
            'requests', 'hits', 'duration_total', 'max_duration',
            'errors', 'server_errors',
        )
    }
    groups = list(
        queryset.values('endpoint', 'channel_id', 'request_date')
        .annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
            duration_total=Sum('duration_total_ms'),
            max_duration=Max('duration_max_ms'),
            errors=Sum('request_count', filter=Q(status__gte=400)),
            server_errors=Sum('request_count', filter=Q(status__gte=500)),
        )
        .order_by('-requests', 'endpoint', 'channel_id', 'request_date')[:20]
    )
    channel_ids = {
        row['channel_id'] for row in groups if row['channel_id']
    }
    channel_names = dict(
        Channel.objects.filter(pk__in=channel_ids).values_list('pk', 'name')
    )
    for row in groups:
        row.update(metric(row))
        channel_id = row['channel_id']
        if channel_id == 0:
            row['channel_label'] = '未识别频道'
        else:
            name = channel_names.get(channel_id)
            row['channel_label'] = (
                f'#{channel_id} {name}' if name else f'#{channel_id}'
            )
        row['endpoint_label'] = (
            '台标查询' if row['endpoint'] == 'icon' else 'DIYP 节目单'
        )
        row['request_date_label'] = (
            '其他日期'
            if row['request_date'] == OTHER_DATE
            else row['request_date'].isoformat()
        )
    return {
        'day': day,
        'diyp': by_endpoint['diyp'],
        'icon': by_endpoint['icon'],
        'total': metric(total_values),
        'rows': groups,
    }


def source_health(site, request):
    if not gate(request, 'web.view_sourcehealth', ('GET', 'HEAD', 'POST')):
        return HttpResponseNotAllowed(['GET','HEAD','POST'])
    from crawl.source_registry import discover
    from .source_cleanup import snapshot, preview, apply
    sources, errors = discover()
    cleanup = snapshot(sources, errors)
    cleanup_token = ''
    preview_items = None
    if request.method == 'POST':
        action = request.POST.get('action', '')
        try:
            if action in ('preview-cleanup', 'confirm-cleanup'):
                site.require(request, 'web.delete_channel_list')
            if action == 'preview-cleanup':
                preview_items, cleanup_token = preview(request.user, sources, errors)
            elif action == 'confirm-cleanup':
                if request.POST.get('confirmed') != 'on':
                    raise ValidationError('请先勾选确认清理范围。')
                result = apply(request.POST.get('token', ''), request.user,
                               allow_errors=request.POST.get('confirmed_errors') == 'on')
                text = (f"已清理 {result['sources']} 个未加载来源的 {result['catalog_rows']} 条目录记录"
                        f"，并将 {result['pending_changes']} 条待处理目录变更标记为已忽略。")
                if result['channel_count']:
                    text += f"仍有 {result['channel_count']} 个频道引用旧来源 ID，请到频道体检中处理。"
                messages.success(request, text)
                return redirect(same_page_url(request))
            elif action == 'recrawl-sparse':
                site.require(request, 'web.add_task', 'web.change_channel')
                from .tasks import enqueue
                from .epg_override import parse_override_params
                today = timezone.localdate()
                limit = max(1, int(options()['notification_sparse_programme_max'] or 1))
                ids = [item['channel'].pk for item in sparse_programmes(today, limit)]
                if not ids:
                    raise ValidationError('当前没有节目条数异常的启用频道。')
                params = parse_override_params({
                    'date': today.isoformat(), 'scope': 'channels',
                    'channel_ids': ids, 'force': True,
                })
                task, _ = enqueue('epg_override', user=request.user, params=params)
                messages.success(request, f'已提交节目条数异常频道的覆盖重抓任务 #{task.pk}（{len(ids)} 个频道，失败保留旧数据）。')
                if request.user.has_perm('web.view_task'):
                    return redirect('admin:operation-detail', pk=task.pk)
                return redirect(same_page_url(request))
            else:
                raise ValidationError('清理操作无效。')
        except (ValidationError, signing.BadSignature) as exc:
            messages.error(request, '；'.join(exc.messages) if isinstance(exc, ValidationError)
                           else '清理确认无效，请重新预览。')
            cleanup_token = ''
            preview_items = None
    elif request.method not in ('GET', 'HEAD'):
        return HttpResponseNotAllowed(['GET','HEAD','POST'])
    names = {key:value.name for key,value in sources.items()}
    names.update({f'xmltv:{pk}':'XMLTV · '+name for pk,name in XmltvFeed.objects.values_list('pk','name')})
    today = timezone.localdate()
    sparse_limit = max(1, int(options()['notification_sparse_programme_max'] or 1))
    sparse_rows = sparse_programmes(today, sparse_limit)
    metrics = {}
    for row in SourceHealth.objects.order_by('source_id','kind'):
        metrics.setdefault(row.source_id,[]).append(row)
        names.setdefault(row.source_id,row.source_id+'（未加载）')
    query = request.GET.get('q','').strip()[:100]
    status = request.GET.get('status','')
    category = request.GET.get('category','')
    rows = []
    stale = timezone.now()-datetime.timedelta(days=2)
    for key,name in sorted(names.items(), key=lambda item:(item[0].startswith('xmltv'),item[1])):
        if query and query.casefold() not in (key+' '+name).casefold():
            continue
        for metric in metrics.get(key,[None]):
            state = 'unknown' if metric is None else ('success' if metric.success else 'failed')
            if status and status != state:
                continue
            if category and (metric is None or metric.category != category):
                continue
            rows.append({'source_id':key,'name':name,'metric':metric,'status':state,
                         'category':CATEGORIES.get(metric.category,'待排查') if metric else '',
                         'stale':metric is not None and metric.checked_at<stale})
    response = TemplateResponse(request,'console/source_health.html',{
        **site.each_context(request),'title':'来源健康','rows':rows,
        'query':query,'selected_status':status,'selected_category':category,
        'categories':CATEGORIES.items(),'errors':errors,
        'cleanup':cleanup,'cleanup_items':preview_items or cleanup['items'],
        'cleanup_token':cleanup_token,'cleanup_errors':cleanup['errors'],
        'can_cleanup_catalog':request.user.has_perm('web.delete_channel_list'),
        'today':today,'sparse_rows':sparse_rows,'sparse_limit':sparse_limit,
    })
    response['Cache-Control']='private, no-store'
    return response
