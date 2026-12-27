"""Preview and manage local logos without deleting live references."""
import datetime
import gzip
import tempfile
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from django.contrib import messages
from django.core import signing
from django.core.paginator import Paginator
from django.db import IntegrityError
from django import forms
from django.http import FileResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.templatetags.static import static
from django.urls import reverse
from .logos import directory, local_name, LOCAL_NAME, address, file_lock
from .models import Channel, Channel_list, LogoMapping
from .ordering import ordered_channels

GRACE_SECONDS = 600


def validate_logo_url(value, *, allow_empty=False):
    from .logos import validate_url
    from urllib.parse import urlsplit
    value = (value or '').strip()
    if not value:
        if allow_empty:
            return ''
        raise forms.ValidationError('请填写台标地址。')
    if value.startswith('/logo/'):
        name = local_name(value)
        target = directory() / name if name else None
        if (not name or target.is_symlink() or not target.is_file()):
            raise forms.ValidationError('本地台标文件不存在，请先上传或转存到 LOGO 管理。')
        return value
    if value.startswith('//'):
        value = 'https:' + value
    try:
        value = validate_url(value)
    except ValueError:
        raise forms.ValidationError(
            '请填写 HTTP/HTTPS 台标地址，或 /logo/文件名 形式的本地地址。'
        ) from None
    if urlsplit(value).fragment:
        raise forms.ValidationError('台标地址不能包含 # 片段。')
    return value


class LogoMappingForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and not self.is_bound:
            from .logos import readable_url
            self.initial['logo_url'] = readable_url(self.instance.logo_url or '')

    class Meta:
        model = LogoMapping
        fields = ('channel_name', 'logo_url')

    def clean_channel_name(self):
        from .catalog import name_key
        name = (self.cleaned_data.get('channel_name') or '').strip()
        if not name:
            raise forms.ValidationError('请填写映射频道名。')
        key = name_key(name)
        matches = LogoMapping.objects.filter(normalized_name=key)
        if self.instance.pk:
            matches = matches.exclude(pk=self.instance.pk)
        if matches.exists():
            raise forms.ValidationError('该频道名与现有映射重复。')
        return name

    def clean_logo_url(self):
        return validate_logo_url(self.cleaned_data.get('logo_url'))


def references():
    used = {}
    for label, url in Channel.objects.values_list('name','logo'):
        name = local_name(url or '')
        if name:
            used.setdefault(name,set()).add(label)
    for label, url in LogoMapping.objects.values_list('channel_name','logo_url'):
        name = local_name(url or '')
        if name:
            used.setdefault(name,set()).add('台标映射：'+label)
    from .options import options
    default_logo = options().get('diyp_default_logo') or ''
    name = local_name(default_logo)
    if name:
        used.setdefault(name,set()).add('DIYP 默认台标')
    for label, url in Channel_list.objects.values_list('out_name','logo'):
        name = local_name(url or '')
        if name:
            used.setdefault(name,set()).add('来源目录：'+label)
    # Existing XML subscriptions must keep working until the next export.
    from utils.general import root_dir
    root = Path(root_dir)
    for path in root.glob('*.xml*'):
        if path.is_symlink() or not (path.name.endswith('.xml') or path.name.endswith('.xml.gz')):
            continue
        try:
            with (gzip.open(path,'rb') if path.name.endswith('.gz') else path.open('rb')) as stream:
                for _, node in ET.iterparse(stream,events=('end',)):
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
    from .options import options
    site.require(request,'web.view_channel')
    base = base_url(request)
    error = ''
    if request.method == 'POST':
        action = request.POST.get('action')
        if action in ('mapping_add', 'mapping_update', 'mapping_delete'):
            site.require(request, 'web.change_channel')
            try:
                if action == 'mapping_add':
                    form = LogoMappingForm(request.POST)
                    if not form.is_valid():
                        raise ValueError(_form_error(form))
                    mapping = form.save()
                    messages.success(request, f'已添加台标映射：{mapping.channel_name}。')
                else:
                    raw_id = request.POST.get('mapping_id', '')
                    if not raw_id.isdecimal():
                        raise ValueError('台标映射编号无效，请刷新页面。')
                    mapping = LogoMapping.objects.filter(pk=int(raw_id)).first()
                    if mapping is None:
                        raise ValueError('台标映射不存在或已被删除。')
                    if action == 'mapping_delete':
                        name = mapping.channel_name
                        mapping.delete()
                        messages.success(request, f'已删除台标映射：{name}。')
                    else:
                        form = LogoMappingForm(request.POST, instance=mapping)
                        if not form.is_valid():
                            raise ValueError(_form_error(form))
                        mapping = form.save()
                        messages.success(request, f'已更新台标映射：{mapping.channel_name}。')
            except IntegrityError:
                messages.error(request, '频道名与现有映射冲突，请刷新页面后重试。')
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect(reverse('admin:logo-management') + '#logo-mappings')
        if action in ('default_logo_update', 'channel_logo_update'):
            site.require(request, 'web.change_channel')
            try:
                if action == 'default_logo_update':
                    from .runtime_config import get_config
                    value = validate_logo_url(request.POST.get('logo_url', ''), allow_empty=True)
                    config = get_config()
                    current = (config.options or {}).get('diyp_default_logo', '')
                    if value == current:
                        messages.info(request, '默认台标没有变化。')
                    else:
                        config.options = {**(config.options or {}), 'diyp_default_logo': value}
                        config.save(update_fields=['options'])
                        messages.success(
                            request,
                            '已更新 DIYP 默认台标。' if value else '已清空 DIYP 默认台标。',
                        )
                    return redirect(reverse('admin:logo-management') + '#logo-default')
                raw_id = request.POST.get('channel_id', '')
                if not raw_id.isdecimal():
                    raise ValueError('频道编号无效，请刷新页面。')
                channel = Channel.objects.filter(pk=int(raw_id)).first()
                if channel is None:
                    raise ValueError('频道不存在或已被删除。')
                raw_url = request.POST.get('logo_url', '')
                if (raw_url or '').strip() == (channel.logo or '').strip():
                    messages.info(request, f'频道“{channel.name}”的台标没有变化。')
                else:
                    value = validate_logo_url(raw_url, allow_empty=True)
                    channel.logo = value
                    channel.save(update_fields=['logo'])
                    messages.success(
                        request,
                        f'已更新频道“{channel.name}”的台标。' if value
                        else f'已清空频道“{channel.name}”的台标。',
                    )
                    if request.user.has_perm('web.add_task'):
                        from django.db import transaction
                        from .quick_edit import revision
                        from .tasks import enqueue
                        user = request.user
                        pk = channel.pk
                        def queue_export():
                            current = Channel.objects.filter(pk=pk).first()
                            if current is not None:
                                enqueue('xml', user=user, params={
                                    'channel_id': pk, 'revision': revision(current),
                                })
                        transaction.on_commit(queue_export, robust=True)
                return redirect(reverse('admin:logo-management') + '#logo-mappings')
            except forms.ValidationError as exc:
                messages.error(request, '；'.join(exc.messages))
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect(reverse('admin:logo-management') + '#logo-mappings')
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
    channels = list(ordered_channels(Channel.objects.all()))
    channels_with_logo = [row for row in channels if (row.logo or '').strip()]
    channels_without_logo = [row for row in channels if not (row.logo or '').strip()]
    logo_mappings = list(LogoMapping.objects.order_by('channel_name','pk'))
    from .catalog import name_key
    from .logos import readable_url
    for channel in channels:
        channel.display_logo = readable_url(channel.logo or '')
    for mapping in logo_mappings:
        mapping.display_logo = readable_url(mapping.logo_url or '')
    channel_names = {name_key(row.name): row.name for row in channels}
    for mapping in logo_mappings:
        mapping.matches_channel = channel_names.get(mapping.normalized_name, '')
    return TemplateResponse(request,'console/logos.html',{
        **site.each_context(request),'title':'LOGO 管理','page':page,'query':query,'usage':usage,
        'total':len(rows),'used_count':sum(row['used'] for row in rows),
        'unused_count':sum(not row['used'] for row in rows),'plan':plan,'error':error,
        'logo_mappings':logo_mappings,
        'channels_with_logo':channels_with_logo,
        'channels_without_logo':channels_without_logo,
        'channel_count':len(channels),
        'configured_count':len(channels_with_logo)+len(logo_mappings),
        'default_logo':readable_url(options().get('diyp_default_logo','')),
        'default_logo_enabled':options().get('diyp_default_logo_enabled',False),
        'placeholder_logo':static('console/channel-placeholder.svg'),
        'pagination_query':params.urlencode()+'&' if params else '',
    })


def _form_error(form):
    messages = [
        str(message)
        for errors in form.errors.values()
        for message in errors
    ]
    return '；'.join(messages) or '映射内容无效。'
