import datetime
from django import forms
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.http import HttpResponseNotAllowed
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone

from .models import WebAccessLog, SourceHealth, XmltvFeed
from .observability import CATEGORIES


def gate(request, permission):
    if not request.user.is_active or not request.user.is_staff or not request.user.has_perm(permission):
        raise PermissionDenied
    return request.method in ('GET', 'HEAD')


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
    today = WebAccessLog.objects.filter(created_at__date=timezone.localdate()).aggregate(
        total=Count('pk'), errors=Count('pk',filter=Q(status__gte=400)),
        server_errors=Count('pk',filter=Q(status__gte=500)), average=Avg('duration_ms'))
    params = request.GET.copy()
    params.pop('page',None)
    from .options import options
    response = TemplateResponse(request,'console/access_logs.html',{
        **site.each_context(request), 'title':'网页访问日志', 'form':form,
        'page':Paginator(records,50).get_page(request.GET.get('page')),
        'today':today, 'enabled':options()['access_log_enabled'],
        'pagination_query':params.urlencode()+'&' if params else '',
    })
    response['Cache-Control']='private, no-store'
    return response


def source_health(site, request):
    if not gate(request, 'web.view_sourcehealth'):
        return HttpResponseNotAllowed(['GET','HEAD'])
    from crawl.source_registry import registry
    sources, errors = registry()
    names = {key:value.name for key,value in sources.items()}
    names.update({f'xmltv:{pk}':'XMLTV · '+name for pk,name in XmltvFeed.objects.values_list('pk','name')})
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
        **site.each_context(request),'title':'来源健康状态','rows':rows,
        'query':query,'selected_status':status,'selected_category':category,
        'categories':CATEGORIES.items(),'errors':errors,'source_count':len(names),
    })
    response['Cache-Control']='private, no-store'
    return response
