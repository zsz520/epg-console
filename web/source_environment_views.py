import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from django import forms
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse,HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.contrib import messages
from crawl.source_registry import discover
from .models import SourceEnvironment
from .source_environment import parse_proxies,parse_extra,mask_proxy,source_targets


class EnvironmentForm(forms.Form):
    proxies=forms.CharField(label='代理列表（按行排序）',required=False,max_length=16000,strip=False,
        widget=forms.Textarea(attrs={'rows':6,'spellcheck':'false','autocomplete':'off','placeholder':'socks5h://127.0.0.1:1080\nhttp://user:password@127.0.0.1:8080'}))
    extra_env=forms.CharField(label='其他环境变量（KEY=value）',required=False,max_length=16000,strip=False,
        widget=forms.Textarea(attrs={'rows':6,'spellcheck':'false','autocomplete':'off','placeholder':'HNYST_TEMPLATES=0731,0734'}))
    workers=forms.IntegerField(label='来源内并发数',min_value=1,max_value=8)
    revision=forms.CharField(required=False,widget=forms.HiddenInput)

    def clean_proxies(self):
        try:return '\n'.join(parse_proxies(self.cleaned_data['proxies']))
        except ValueError as exc:raise forms.ValidationError(str(exc)) from None

    def clean_extra_env(self):
        try:return parse_extra(self.cleaned_data['extra_env'])
        except ValueError as exc:raise forms.ValidationError(str(exc)) from None


def staff(request):
    if not request.user.is_authenticated or not request.user.is_active or not (request.user.is_staff or request.user.is_superuser):
        raise PermissionDenied


def limited(source,action):
    directory=Path(settings.DATA_DIR)/'source-environment';directory.mkdir(mode=0o700,exist_ok=True)
    path=directory/(source+'-'+action+'.rate')
    with path.open('a+') as stream:
        os.chmod(path,0o600)
        fcntl.flock(stream,fcntl.LOCK_EX)
        stream.seek(0)
        try:times=json.load(stream)
        except (ValueError,TypeError):times=[]
        now=time.time()
        times=[stamp for stamp in times if isinstance(stamp,(int,float)) and now-60<stamp<=now]
        if len(times)>=10:return True
        times.append(now);stream.seek(0);stream.truncate();json.dump(times,stream)
    return False


def container_proxies(source):
    prefix=source.upper()
    keys=[prefix+'_PROXIES',prefix+'_PROXY']
    if source=='hnyst':keys+=['HN0734_PROXIES','HN0734_PROXY','HNYD_PROXY']
    keys+=['ALL_PROXY','HTTPS_PROXY','HTTP_PROXY','all_proxy','https_proxy','http_proxy']
    for key in keys:
        raw=(os.getenv(key) or '').strip()
        if raw:
            import re
            return [p if '://' in p else 'socks5h://'+p for p in re.split(r'[,;\s]+',raw) if p],key
    return [],''


def response_private(response):
    response['Cache-Control']='no-store'
    response['Referrer-Policy']='same-origin'
    return response


def center(site,request,source_id=None):
    staff(request)
    sources,errors=discover()
    from .options import options
    source_limit=options()['source_concurrency']
    if source_id and source_id not in sources:
        return response_private(JsonResponse({'error':'来源未注册，请检查来源文件。'},status=404))
    if not source_id:
        if request.method!='GET':return HttpResponseNotAllowed(['GET'])
        saved={row.source_id:row for row in SourceEnvironment.objects.select_related('updated_by')}
        rows=[]
        for key,source in sources.items():
            row=saved.get(key)
            configured=row.proxies.splitlines() if row and row.proxies else []
            inherited,variable=container_proxies(key)
            rows.append({'id':key,'name':source.name,
                'proxies':[mask_proxy(p) for p in configured or inherited],
                'origin':'后台' if configured else ('容器 · '+variable if inherited else '未配置'),
                'workers':row.workers if row else 1,
                'updated_at':row.updated_at if row else None,
                'updated_by':row.updated_by if row else None,
                'extra_origin':'后台' if row and row.extra_env else '容器 / 来源默认值'})
        return response_private(TemplateResponse(request,'console/source_environments.html',{
            **site.each_context(request),'title':'环境变量','rows':rows,'source_errors':errors,'source_concurrency':source_limit}))
    source=sources[source_id]
    saved=SourceEnvironment.objects.filter(source_id=source_id).first()
    initial={'proxies':saved.proxies if saved else '',
             'extra_env':'\n'.join(k+'='+v for k,v in saved.extra_env.items()) if saved else '',
             'workers':saved.workers if saved else 1,
             'revision':saved.updated_at.isoformat() if saved else ''}
    if request.method not in ('GET','POST'):return HttpResponseNotAllowed(['GET','POST'])
    if request.method=='POST' and limited(source_id,'save'):
        return response_private(JsonResponse({'error':'本来源每分钟最多保存或提交 10 次，请稍后重试。'},status=429))
    if (request.method=='POST' and request.POST.get('action')=='override'
            and not request.user.has_perms(('web.add_task','web.change_channel'))):
        raise PermissionDenied
    form=EnvironmentForm(request.POST if request.method=='POST' else None,initial=initial)
    if request.method=='POST' and form.is_valid():
        with transaction.atomic():
            current=SourceEnvironment.objects.select_for_update().filter(source_id=source_id).first()
            actual=current.updated_at.isoformat() if current else ''
            if actual!=form.cleaned_data['revision']:
                form.add_error(None,'配置已被其他页面更新，请刷新后重新编辑。')
            else:
                SourceEnvironment.objects.update_or_create(source_id=source_id,defaults={
                    'proxies':form.cleaned_data['proxies'],'extra_env':form.cleaned_data['extra_env'],
                    'workers':form.cleaned_data['workers'],
                    'updated_by':request.user})
        if not form.errors:
            if request.POST.get('action')=='crawl':
                from .tasks import enqueue
                kind='xmltv' if source_id=='xmltv' else 'catalog'
                task,_=enqueue(kind,source=source_id,user=request.user,params={'environment_crawl':True})
                message=(f'配置已保存，XMLTV 更新任务 #{task.pk} 已提交；仅更新文件快照和来源目录，节目入库请另行抓取。'
                         if source_id=='xmltv' else f'配置已保存，任务 #{task.pk} 已提交；目录完成后抓取已配置频道的节目。')
                messages.success(request,message)
            elif request.POST.get('action')=='override':
                from django.core.exceptions import ValidationError
                from django.utils import timezone
                from .epg_override import parse_override_params
                from .tasks import enqueue
                try:
                    params=parse_override_params({
                        'date':timezone.localdate().isoformat(),'scope':'sources',
                        'sources':[source_id],'force':True,
                    })
                except ValidationError as exc:
                    form.add_error(None,'；'.join(exc.messages))
                else:
                    task,_=enqueue('epg_override',source=source_id,user=request.user,params=params)
                    messages.success(request,f'配置已保存，今天该来源的覆盖重抓任务 #{task.pk} 已提交；失败频道保留旧数据。')
                    return redirect('admin:source-environment-edit',source_id=source_id)
            else:messages.success(request,'配置已保存；下一次来源调用使用新配置，无需重启。')
            if not form.errors:
                return redirect('admin:source-environment-edit',source_id=source_id)
    inherited,variable=container_proxies(source_id)
    return response_private(TemplateResponse(request,'console/source_environment_edit.html',{
        **site.each_context(request),'title':'编辑环境变量','source':source,'form':form,'source_concurrency':source_limit,
        'inherited':[mask_proxy(p) for p in inherited],'inherited_variable':variable,
        'health_targets':source_targets(source),
        'test_proxies':[{'index':i,'label':mask_proxy(p)} for i,p in enumerate((saved.proxies.splitlines() if saved and saved.proxies else inherited))]}))


def test(site,request,source_id):
    staff(request)
    if request.method!='POST':return HttpResponseNotAllowed(['POST'])
    sources,_=discover()
    if source_id not in sources:return JsonResponse({'error':'来源未注册。'},status=404)
    if limited(source_id,'test'):return JsonResponse({'error':'每来源每分钟最多测试 10 次。'},status=429)
    try:
        data=json.loads(request.body)
        index=data.get('index')
        if index is not None and (type(index) is not int or index<0 or index>=20):
            raise ValueError
    except (ValueError,TypeError,AttributeError):
        return JsonResponse({'error':'测试参数无效。'},status=400)
    try:
        process=subprocess.run([sys.executable,'-m','web.source_environment_test_runner',source_id],
            input=json.dumps({'index':index}),capture_output=True,text=True,timeout=55)
        result=json.loads(process.stdout) if process.returncode==0 else {'error':'测试进程异常，请检查来源和网络。'}
    except (subprocess.TimeoutExpired,ValueError):result={'error':'测试超时，代理未在限定时间内响应。'}
    return response_private(JsonResponse(result))
