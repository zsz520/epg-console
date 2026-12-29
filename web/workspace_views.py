"""Small management workspaces sharing existing permissions and tasks."""
import re
from django.contrib import messages
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.db.models import Q
from django.http import HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse

from .models import ChangeSet, Channel, InspectionReport, CatalogChange, AlertEvent, AlertState
from .pagination import paginate, same_page_url


def page(request, query):
    return paginate(request, query)


def context(site, request, title):
    return {**site.each_context(request),'title':title}


def inspection(site, request):
    site.require(request,'web.view_channel','web.view_epg','web.view_inspectionreport')
    from .channel_inspection import inspect, LABELS
    report_id = request.GET.get('report', '')
    report = (InspectionReport.objects.filter(pk=report_id).first()
              if report_id.isascii() and report_id.isdigit() and len(report_id) <= 19 else InspectionReport.objects.first())
    if request.method=='POST':
        try:
            action=request.POST.get('action')
            if action in ('crawl','override'):
                site.require(request,'web.add_task','web.change_channel')
                report=get_object_or_404(InspectionReport,pk=request.POST.get('report'))
                ids={int(pk) for pk in request.POST.getlist('channel_ids')}
                valid={row['channel_id'] for row in report.issues}
                if not ids or len(ids)>1000 or not ids<=valid:raise ValidationError('请选择本次报告中的 1–1000 个异常频道。')
                ids=list(Channel.objects.filter(pk__in=ids,ineed=1,has_epg=1).values_list('pk',flat=True))
                if not ids:raise ValidationError('所选频道当前未启用节目抓取。')
                from .tasks import enqueue
                if action=='override':
                    from .epg_override import parse_override_params
                    params=parse_override_params({
                        'date':report.day.isoformat(),'scope':'channels',
                        'channel_ids':ids,'force':True,
                    })
                    task,_=enqueue('epg_override',user=request.user,params=params)
                else:
                    task,_=enqueue('epg',user=request.user,params={'channel_ids':ids,'inspection':report.pk})
                if not request.user.has_perm('web.view_task'):
                    messages.success(request, f'已提交节目单任务 #{task.pk}。')
                    return redirect(same_page_url(request))
                return redirect('admin:operation-detail',pk=task.pk)
            site.require(request,'web.add_inspectionreport')
            scope=request.POST.get('scope','enabled')
            if scope not in ('enabled','all'):raise ValidationError('检查范围无效。')
            report=inspect(request.user,scope)
            return redirect(same_page_url(request, drop=('page',), report=report.pk))
        except (ValidationError,ValueError) as exc:messages.error(request,'；'.join(exc.messages) if isinstance(exc,ValidationError) else '频道选择无效。')
    elif request.method!='GET':return HttpResponseNotAllowed(['GET','POST'])
    all_rows=report.issues if report else []
    fixed_rows=[row for row in all_rows if row.get('fixed')]
    active_rows=[row for row in all_rows if not row.get('fixed')]
    rows=all_rows
    kind=request.GET.get('kind','');query=request.GET.get('q','').strip()[:100]
    if kind:rows=[row for row in rows if row['kind']==kind]
    fixed_only=request.GET.get('fixed')=='1'
    if fixed_only:rows=[row for row in rows if row.get('fixed')]
    if query:rows=[row for row in rows if query.casefold() in (row['name']+' '+row['message']).casefold()]
    data=context(site,request,'频道体检')
    if report:
        by_label = {label:key for key,label in LABELS.items()}
        data['issue_summary'] = [(by_label.get(label, ''), label, count)
                                 for label, count in report.summary.items()]
    data.update(report=report, rows=page(request, rows), kinds=LABELS.items(), selected_kind=kind,
                fixed_only=fixed_only, query=query, active_count=len(active_rows),
                fixed_count=len(fixed_rows),
                can_crawl=request.user.has_perms(('web.add_task', 'web.change_channel')),
                affected_count=len({row['channel_id'] for row in active_rows}))
    return TemplateResponse(request,'console/channel_inspection.html',data)


def changes(site, request, pk=None):
    site.require(request,'web.view_changeset')
    from .change_history import (
        OPERATIONS, admin_path_prefixes, reversible, undo, changed_fields, operation_label, operator_label,
    )
    if pk is not None:
        row=get_object_or_404(ChangeSet,pk=pk)
        row.operator_label=operator_label(row)
        row.undone_label = (
            row.undone_by.get_username()
            if row.undone_by_id and row.undone_by
            else (row.undone_actor or '已删除的账号')
        )
        models = {entry['model'] for entry in row.entries}
        for model in models:
            site.require(request, 'web.view_' + model)
        can_undo = reversible(row) and request.user.has_perms(
            ['web.change_changeset', *('web.change_' + model for model in models)])
        if request.method=='POST':
            if request.POST.get('confirmed')!='on':messages.error(request,'请先勾选确认撤销。')
            else:
                try:
                    undo(row.pk,request.user);messages.success(request,'本次修改已撤销，其他字段保留。')
                    return redirect('admin:change-detail',pk=row.pk)
                except ValidationError as exc:messages.error(request,'；'.join(exc.messages))
                except DatabaseError:messages.error(request,'撤销遇到数据库冲突，所有对象均未修改；请刷新后重试。')
        elif request.method!='GET':return HttpResponseNotAllowed(['GET','POST'])
        details=[]
        for entry in row.entries:
            fields = changed_fields(entry['model'], entry['before'], entry['after'])
            details.append({'entry':entry,'fields':fields,'subject':{'channel':'频道','runtimeconfig':'系统设置'}[entry['model']],
                            'operation':{'update':'修改','create':'新增','delete':'删除'}[entry['operation']]})
        return TemplateResponse(request,'console/change_detail.html',{
            **context(site,request,'修改详情'),'change':row, 'operation_label':operation_label(row.title),
            'details':details, 'can_undo':can_undo})
    if request.method!='GET':return HttpResponseNotAllowed(['GET'])
    query=request.GET.get('q','').strip()[:100]
    rows=ChangeSet.objects.select_related('user','undone_by')
    if query:
        prefixes = admin_path_prefixes()
        paths = [f'/{prefix}/{relative}' for prefix in prefixes
                 for relative, label in OPERATIONS.items() if query in label]
        dynamic = [rf'^/{re.escape(prefix)}/{pattern}$' for prefix in prefixes
                   for label, pattern in (
                       ('快速编辑频道', r'(?:web/channel|channels|changes)/\d+/quick/?'),
                       ('编辑频道', r'(?:web/channel|channels)/\d+/change/?'),
                       ('删除频道', r'(?:web/channel|channels)/\d+/delete/?'),
                       ('撤销修改', r'changes/\d+/?'),
                   ) if query in label]
        condition = Q(title__icontains=query) | Q(title__in=paths) | Q(user__username__icontains=query)
        if dynamic:
            condition |= Q(title__regex='(?:' + '|'.join(dynamic) + ')')
        rows = rows.filter(condition)
    items = page(request, rows)
    for item in items:
        item.operation_label = operation_label(item.title)
        item.operator_label = operator_label(item)
        item.can_view = request.user.has_perms({'web.view_' + entry['model'] for entry in item.entries})
    return TemplateResponse(request,'console/changes.html',{**context(site,request,'修改记录'),'rows':items,'query':query})


def catalog_changes(site, request):
    site.require(request,'web.view_catalogchange','web.view_channel_list','web.view_channel')
    from .catalog_changes import ACTIONS, actions_for, preview, apply, channel_mappings
    data=context(site,request,'目录变更')
    if request.method=='POST':
        try:
            if request.POST.get('action')=='confirm':
                if request.POST.get('confirmed')!='on':raise ValidationError('请勾选确认应用预览中的修改。')
                count,channels=apply(request.POST.get('token',''),request.user)
                messages.success(request,f'已处理 {count} 条变更，修改／新增 {channels} 个频道。')
                return redirect(same_page_url(request))
            ids=[int(pk) for pk in request.POST.getlist('ids')]
            action=request.POST.get('operation','')
            rows,token=preview(ids,action,request.user)
            from .change_history import changed_fields
            for row in rows:
                row['fields'] = changed_fields('channel', row['before'], row['after'])
            return TemplateResponse(request,'console/catalog_change_preview.html',{
                **data,'planned':rows,'token':token,'action_label':ACTIONS[action],'event_count':len(ids)})
        except (ValidationError,signing.BadSignature,ValueError) as exc:
            messages.error(request,'；'.join(exc.messages) if isinstance(exc,ValidationError) else '选择或确认凭证无效，请重新预览。')
        except DatabaseError:messages.error(request,'数据库正在处理其他修改，未应用此次变更；请重新预览。')
    elif request.method!='GET':return HttpResponseNotAllowed(['GET','POST'])
    rows=CatalogChange.objects.all();source=request.GET.get('source','');kind=request.GET.get('kind','');status=request.GET.get('status','pending')
    if source:rows=rows.filter(source=source)
    if kind:rows=rows.filter(kind=kind)
    if status:rows=rows.filter(status=status)
    pagination=page(request,rows)
    mappings = channel_mappings({(row.source, row.old_id or row.new_id) for row in pagination})
    for row in pagination:
        row.affected=mappings.get((row.source,row.old_id or row.new_id),[])
    actions = actions_for(request.user)
    data.update(rows=pagination, actions=actions.items(), can_process=bool(actions) and rows.filter(status='pending').exists(),
                source=source,selected_kind=kind,selected_status=status,
                sources=CatalogChange.objects.order_by('source').values_list('source',flat=True).distinct(),
                kinds=CatalogChange._meta.get_field('kind').choices,statuses=CatalogChange._meta.get_field('status').choices)
    return TemplateResponse(request,'console/catalog_changes.html',data)


def notifications(site, request):
    site.require(request,'web.view_alertevent')
    if request.method=='POST':
        site.require(request,'web.change_runtimeconfig')
        from .notifications import queue_test
        try:
            queue_test(request.user);messages.success(request,'测试通知已排队；结果将在下方显示，未开启自动通知也可测试。')
        except ValidationError as exc:messages.error(request,'；'.join(exc.messages))
        return redirect('admin:notifications')
    if request.method!='GET':return HttpResponseNotAllowed(['GET','POST'])
    from .options import options
    opts=options()
    rows=page(request,AlertEvent.objects.select_related('state'))
    for row in rows:
        row.phase_label={'opened':'首次异常','reminder':'持续提醒','recovered':'恢复','test':'测试'}.get(row.phase,row.phase)
        row.status_label={'pending':'待发送','sending':'发送中','sent':'已发送','failed':'发送失败','cancelled':'已取消'}.get(row.status,row.status)
    return TemplateResponse(request,'console/notifications.html',{
        **context(site,request,'异常通知'),'rows':rows,
        'active_alerts':AlertState.objects.filter(active=True),'enabled':opts['notification_enabled'],
        'webhook_configured':bool(opts['notification_webhook_url'])})
