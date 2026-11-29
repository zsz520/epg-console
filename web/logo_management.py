"""Preview and manage local logos without deleting live references."""
import datetime
import gzip
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.http import FileResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from .logos import directory, local_name, LOCAL_NAME, address, file_lock
from .models import Channel, Channel_list

GRACE_SECONDS = 600


def references():
    used = {}
    for label, url in Channel.objects.values_list('name','logo'):
        name = local_name(url or '')
        if name:
            used.setdefault(name,set()).add(label)
    for label, url in Channel_list.objects.values_list('out_name','logo'):
        name = local_name(url or '')
        if name:
            used.setdefault(name,set()).add('来源目录：'+label)
    # Existing XML subscriptions must keep working until the next export.
    root = Path(settings.DATA_DIR) / 'download'
    for path in root.glob('*.xml*'):
        if path.is_symlink() or not (path.name.endswith('.xml') or path.name.endswith('.xml.gz')):
            continue
        try:
            with (gzip.open(path,'rb') if path.name.endswith('.gz') else path.open('rb')) as stream:
                for event, node in ET.iterparse(stream,events=('end',)):
                    if node.tag.split('}')[-1] == 'icon':
                        name = local_name(node.get('src',''))
                        if name:
                            used.setdefault(name,set()).add('XML：'+path.name)
                    node.clear()
        except (OSError, ET.ParseError, EOFError):
            raise ValueError('无法核对已生成 XML 的台标引用，请先重新生成 XML 后再清理。') from None
    return used


def inventory(base):
    used = references()
    rows = []
    for path in directory().iterdir():
        if path.name.startswith('.') or path.is_symlink() or not path.is_file() or not LOCAL_NAME.fullmatch(path.name):
            continue
        stat = path.stat()
        labels = sorted(used.get(path.name,()))
        rows.append({'name':path.name,'url':address(base,path.name)+'?v='+str(stat.st_mtime_ns),
                     'size':stat.st_size,'mtime':stat.st_mtime_ns,
                     'updated':datetime.datetime.fromtimestamp(stat.st_mtime,datetime.timezone.utc),
                     'used':bool(labels),'labels':labels,'recent':time.time()-stat.st_mtime<GRACE_SECONDS})
    return sorted(rows,key=lambda row:row['name'].casefold())


def delete_files(allowed, selected):
    from django.db import transaction
    from django.db.models import F
    # Serialize file replacement and reserve the SQLite writer lock before
    # reading references, so a concurrent channel save cannot race deletion.
    with file_lock(), transaction.atomic():
        Channel.objects.filter(pk=0).update(logo=F('logo'))
        used = references()
        removed = skipped = 0
        for name in selected:
            path = directory()/name
            if name in used or path.is_symlink() or not path.is_file() or not LOCAL_NAME.fullmatch(name):
                skipped += 1
                continue
            stat = path.stat()
            if list(allowed[name]) != [stat.st_size,stat.st_mtime_ns] or time.time()-stat.st_mtime<GRACE_SECONDS:
                skipped += 1
                continue
            path.unlink()
            removed += 1
        return removed, skipped


def center(site, request):
    from .logo_views import base_url
    site.require(request,'web.view_channel')
    base = base_url(request)
    error = ''
    if request.method == 'POST':
        if request.POST.get('action') != 'download':
            site.require(request,'web.change_channel')
        try:
            plan = signing.loads(request.POST.get('plan',''),salt='logo-management',max_age=1800)
            if plan['user'] != request.user.pk:
                raise ValueError('管理页面已失效，请刷新重试。')
            action = request.POST.get('action')
            allowed = {row[0]:row[1:] for row in plan['files']}
            selected = list(dict.fromkeys(request.POST.getlist('selected')))
            if any(name not in allowed for name in selected):
                raise ValueError('文件选择无效，请刷新重试。')
            if action == 'download':
                if not selected or len(selected)>200:
                    raise ValueError('每次请选择 1–200 个文件下载。')
                spool = tempfile.SpooledTemporaryFile(max_size=8*1024*1024)
                try:
                    total = 0
                    with zipfile.ZipFile(spool,'w',compression=zipfile.ZIP_DEFLATED) as archive:
                        for name in selected:
                            path = directory()/name
                            if path.is_symlink() or not path.is_file() or not LOCAL_NAME.fullmatch(name):
                                raise ValueError('文件已经变化，请刷新重试。')
                            total += path.stat().st_size
                            if total>50*1024*1024:
                                raise ValueError('批量下载最多 50 MiB，请分批选择。')
                            archive.write(path,name)
                    spool.seek(0)
                    return FileResponse(spool,as_attachment=True,filename='channel-logos.zip',content_type='application/zip')
                except BaseException:
                    spool.close()
                    raise
            if action not in ('delete_selected','delete_unused'):
                raise ValueError('无效操作。')
            selected = list(allowed) if action=='delete_unused' else selected
            if not selected:
                raise ValueError('请先选择文件。')
            removed, skipped = delete_files(allowed,selected)
            messages.success(request,f'已删除 {removed} 个未使用台标；{skipped} 个仍被引用、最近创建或已经变化的文件已保留。')
            return redirect('admin:logo-management')
        except (KeyError,signing.BadSignature):
            error = '文件或管理凭证无效，请刷新页面后重试。'
        except ValueError as exc:
            error = str(exc)
        except OSError:
            error = '无法访问台标文件，请检查 data/logo 权限或磁盘状态。'
    rows = []
    try:
        rows = inventory(base)
    except (ValueError, OSError) as exc:
        error = str(exc) if isinstance(exc,ValueError) else '无法读取 data/logo，请检查目录权限。'
    query = request.GET.get('q','').strip()[:100]
    usage = request.GET.get('usage','')
    filtered = [row for row in rows if (not query or query.casefold() in (row['name']+' '+' '.join(row['labels'])).casefold())
                and (usage not in ('used','unused') or row['used']==(usage=='used'))]
    page = Paginator(filtered,50).get_page(request.GET.get('page'))
    plan = signing.dumps({'user':request.user.pk,'files':[[row['name'],row['size'],row['mtime']] for row in rows]},salt='logo-management',compress=True)
    params = request.GET.copy()
    params.pop('page',None)
    return TemplateResponse(request,'console/logos.html',{
        **site.each_context(request),'title':'LOGO 管理','page':page,'query':query,'usage':usage,
        'total':len(rows),'used_count':sum(row['used'] for row in rows),
        'unused_count':sum(not row['used'] for row in rows),'plan':plan,'error':error,
        'pagination_query':params.urlencode()+'&' if params else '',
    })
