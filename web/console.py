import datetime
import json
from pathlib import Path
from django.conf import settings
from django.contrib import messages
from django.contrib.admin import AdminSite
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import JsonResponse, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from .catalog import SOURCE_NAMES, import_catalog
from crawl.source_registry import registry as source_registry
from .models import (
    Channel,
    Channel_list,
    ChangeSet,
    CrawlFailure,
    Epg,
    InspectionReport,
    SourceHealth,
    Task,
    XmltvFeed,
)
from .pagination import paginate
from .public_stats import overview as public_access_overview
from .tasks import enqueue

TASK_PERMISSIONS = {
    'catalog': 'web.change_channel_list',
    'epg': 'web.change_channel',
    'epg_override': 'web.change_channel',
    'xml': 'web.change_channel',
    'xmltv': 'web.change_xmltvfeed',
    'push': 'web.change_runtimeconfig',
}


def allowed_tasks(user):
    if not user.has_perm('web.add_task'):
        return set()
    return {kind for kind, permission in TASK_PERMISSIONS.items() if user.has_perm(permission)}


class ConsoleSite(AdminSite):
    site_header = 'EPG 控制台'
    site_title = 'EPG 控制台'
    index_title = '总览'
    index_template = 'console/dashboard.html'

    def login(self, request, extra_context=None):
        if request.method == 'POST':
            from .network import client_ip
            from .rate_limit import consume
            allowed, retry = consume(
                'admin-login', client_ip(request) or 'unknown', 10,
            )
            if not allowed:
                response = HttpResponse(
                    '登录尝试过于频繁，请稍后重试。',
                    status=429,
                    content_type='text/plain; charset=utf-8',
                )
                response['Retry-After'] = str(retry)
                response['Cache-Control'] = 'no-store'
                return response
        return super().login(request, extra_context=extra_context)

    def get_app_list(self, request, app_label=None):
        apps = super().get_app_list(request, app_label)
        if request.user.is_active and request.user.is_staff and not any(a['app_label']=='web' for a in apps):
            apps.append({'name':'EPG 管理','app_label':'web','app_url':reverse('admin:index'),'has_module_perms':True,'models':[]})
        for app in apps:
            if app['app_label'] == 'web' and request.user.has_perm('web.view_task'):
                position = next((i for i, model in enumerate(app['models']) if model['object_name'] == 'Task'), 0)
                app['models'] = [model for model in app['models'] if model['object_name'] != 'Task']
                app['models'].insert(position, {'name': '任务中心', 'object_name': 'TaskWorkspace',
                    'perms': {'view': True}, 'admin_url': reverse('admin:operations'),
                    'add_url': None, 'view_only': True})
            if app['app_label'] == 'web':
                app['models'].insert(3,{'name':'环境变量','object_name':'SourceEnvironmentWorkspace','perms':{'view':True},
                    'admin_url':reverse('admin:source-environments'),'add_url':None,'view_only':True})
                if request.user.has_perm('web.view_runtimeconfig'):
                    app['models'].insert(2,{'name':'设置中心','object_name':'SettingsWorkspace','perms':{'view':True},
                        'admin_url':reverse('admin:settings-center'),'add_url':None,'view_only':True})
                    app['models'].insert(3,{'name':'维护中心','object_name':'MaintenanceWorkspace','perms':{'view':True},
                        'admin_url':reverse('admin:maintenance'),'add_url':None,'view_only':True})
                    app['models'].insert(4,{'name':'文件管理','object_name':'FileWorkspace','perms':{'view':True},
                        'admin_url':reverse('admin:files'),'add_url':None,'view_only':True})
                if request.user.has_perm('web.view_channel'):
                    position=next(i+1 for i,model in enumerate(app['models'])
                        if model['object_name']=='SourceEnvironmentWorkspace')
                    app['models'].insert(position,{'name':'台标管理','object_name':'LogoWorkspace','perms':{'view':True},
                        'admin_url':reverse('admin:logo-management'),'add_url':None,'view_only':True})
                    position+=1
                    app['models'].insert(position,{'name':'别名管理','object_name':'AliasWorkspace','perms':{'view':True},
                        'admin_url':reverse('admin:channel-aliases'),'add_url':None,'view_only':True})
                    position+=1
                position=next((i+1 for i,model in enumerate(app['models']) if model['object_name']=='AliasWorkspace'),
                              next((i+1 for i,model in enumerate(app['models']) if model['object_name']=='LogoWorkspace'),
                                   next(i+1 for i,model in enumerate(app['models']) if model['object_name']=='SourceEnvironmentWorkspace')))
                for permission,label,object_name,url in [
                        (('web.view_inspectionreport','web.view_channel','web.view_epg'),'频道体检','InspectionWorkspace',reverse('admin:channel-inspection')),
                        ('web.view_changeset','修改记录','ChangeWorkspace',reverse('admin:changes')),
                        (('web.view_catalogchange','web.view_channel_list','web.view_channel'),'目录变更','CatalogChangesWorkspace',reverse('admin:catalog-changes')),
                        ('web.view_alertevent','异常通知','NotificationsWorkspace',reverse('admin:notifications')),
                        ('web.view_sourcehealth','来源健康','SourceHealthWorkspace',reverse('admin:source-health')),
                        ('web.view_webaccesslog','访问日志','WebAccessWorkspace',reverse('admin:access-logs'))]:
                    if request.user.has_perms(permission if isinstance(permission,tuple) else (permission,)):
                        app['models'].insert(position,{'name':label,'object_name':object_name,'perms':{'view':True},
                            'admin_url':url,'add_url':None,'view_only':True})
                        position+=1
                app['models'].sort(key=lambda model: model['object_name'] == 'XmltvFeed')
        menu_labels = {
            'User': '用户管理',
            'Group': '权限分组',
            'ApiAccessKey': '接口密钥',
            'Epg': '节目列表',
            'Channel_list': '来源目录',
            'XmltvFeed': 'XML 来源',
        }
        for app in apps:
            for model in app.get('models', []):
                if model.get('object_name') in menu_labels:
                    model['name'] = menu_labels[model['object_name']]
        return [app for app in apps if app['models']]

    def get_urls(self):
        from django.views.decorators.csrf import csrf_protect
        from .csrf import refresh
        return [
            path('channel-inspection/',self.admin_view(self.inspection),name='channel-inspection'),
            path('changes/',self.admin_view(self.changes),name='changes'),
            path('changes/<int:pk>/',self.admin_view(self.changes),name='change-detail'),
            path('catalog-changes/',self.admin_view(self.catalog_changes),name='catalog-changes'),
            path('notifications/',self.admin_view(self.notifications),name='notifications'),
            path('access-logs/',self.access_logs,name='access-logs'),
            path('source-health/',csrf_protect(self.source_health),name='source-health'),
            path('csrf-token/',refresh,name='csrf-token'),
            path('source-environments/',csrf_protect(self.source_environment),name='source-environments'),
            path('source-environments/<str:source_id>/',csrf_protect(self.source_environment),name='source-environment-edit'),
            path('source-environments/<str:source_id>/test/',csrf_protect(self.source_environment_test),name='source-environment-test'),
            path('maintenance/',self.admin_view(self.maintenance),name='maintenance'),
            path('files/',self.admin_view(self.files),name='files'),
            path('files/download/',self.admin_view(self.file_download),name='file-download'),
            path('files/edit/',self.admin_view(self.file_edit),name='file-edit'),
            path('maintenance/backups/<str:name>/',self.admin_view(self.backup_download),name='backup-download'),
            path('channels/transfer/',self.admin_view(self.channel_transfer),name='channel-transfer'),
            path('channels/export/<str:kind>/',self.admin_view(self.channel_export),name='channel-export'),
            path('programmes/purge/',self.admin_view(self.programme_purge),name='programme-purge'),
            path('operations/', self.admin_view(self.operations), name='operations'),
            path('settings/', self.admin_view(self.settings_view), name='settings-center'),
            path('operations/start/', self.admin_view(self.start), name='operation-start'),
            path('operations/override-preview/', self.admin_view(self.override_preview), name='override-preview'),
            path('operations/<int:pk>/', self.admin_view(self.task_detail), name='operation-detail'),
            path('operations/<int:pk>/cancel/', self.admin_view(self.cancel), name='operation-cancel'),
            path('catalog/', self.admin_view(self.catalog), name='catalog'),
            path('xmltv/reorder/', self.admin_view(self.xmltv_reorder), name='xmltv-reorder'),
            path('catalog/search/', self.admin_view(self.catalog_search), name='catalog-search'),
            path('sources/preview/', self.admin_view(self.source_preview), name='source-preview'),
            path('channels/<int:pk>/quick/', self.admin_view(self.quick_channel), name='quick-channel'),
            path('channels/reorder/', self.admin_view(self.reorder_channels), name='channel-reorder'),
            path('channels/logos/store/', self.admin_view(self.logo_store), name='logo-store'),
            path('channels/logos/', self.admin_view(self.logo_bulk), name='logo-bulk'),
            path('logos/', self.admin_view(self.logo_management), name='logo-management'),
            path('channel-aliases/', self.admin_view(self.channel_aliases), name='channel-aliases'),
        ] + super().get_urls()

    def access_logs(self, request):
        from .monitoring_views import access_logs
        return access_logs(self,request)

    def inspection(self,request):
        from .workspace_views import inspection
        return inspection(self,request)

    def changes(self,request,pk=None):
        from .workspace_views import changes
        return changes(self,request,pk)

    def catalog_changes(self,request):
        from .workspace_views import catalog_changes
        return catalog_changes(self,request)

    def notifications(self,request):
        from .workspace_views import notifications
        return notifications(self,request)

    def source_health(self, request):
        from .monitoring_views import source_health
        return source_health(self,request)

    def logo_store(self, request):
        from .logo_views import single
        return single(request)

    def logo_bulk(self, request):
        from .logo_views import bulk
        return bulk(self, request)

    def logo_management(self, request):
        from .logo_management import center
        return center(self, request)

    def channel_aliases(self, request):
        from .alias_management import center
        return center(self, request)

    def source_environment(self,request,source_id=None):
        from .source_environment_views import center
        return center(self,request,source_id)

    def source_environment_test(self,request,source_id):
        from .source_environment_views import test
        return test(self,request,source_id)

    def require(self, request, *permissions):
        if not request.user.has_perms(permissions):
            raise PermissionDenied

    def maintenance(self,request):
        from .maintenance_views import center
        return center(self,request)

    def files(self, request):
        from .file_views import center
        return center(self, request)

    def file_download(self, request):
        from .file_views import download
        return download(self, request)

    def file_edit(self, request):
        from .file_views import edit
        return edit(self, request)

    def backup_download(self,request,name):
        from .maintenance_views import download
        return download(request,name)

    def channel_transfer(self,request):
        from .data_views import transfer
        return transfer(self,request)

    def channel_export(self,request,kind):
        from .data_views import export
        return export(self,request,kind)

    def programme_purge(self,request):
        from .data_views import purge
        return purge(self,request)

    def each_context(self, request):
        from .options import options
        opts=options()
        return {**super().each_context(request),'site_header':opts['admin_name'],'site_title':opts['admin_name'],
                'allowed_tasks': allowed_tasks(request.user),'site_url':reverse('public-index')}

    def settings_view(self, request):
        self.require(request,'web.view_runtimeconfig')
        from .settings_form import SettingsForm
        from .runtime_config import get_config
        from .scheduling import summaries
        from .options import options
        config=get_config()
        previous=options(config)
        previous_projection=(config.split_midnight,config.fill_programme_gaps)
        form=SettingsForm(request.POST if request.method=='POST' else None,instance=config)
        if request.method=='POST':
            self.require(request,'web.change_runtimeconfig')
            if form.is_valid():
                saved=form.save()
                current=options(saved)
                path_keys={'epg_prefix','web_prefix','admin_prefix'}
                if any(previous[key]!=current[key] for key in path_keys):
                    from .path_config import reload_urls
                    reload_urls({key:current[key] for key in path_keys})
                export_keys={'all_filename','cc_filename','local_filename','overseas_filename','cc_categories','local_categories','overseas_categories',
                    'exclude_categories','include_channels','export_days','title_suffix','description_suffix','traditional_to_simplified',
                    'export_display_name','export_include_logos','export_include_descriptions',
                    'export_generator_info_url','export_include_placeholder',
                    'gap_filler_title','fill_midnight_start','midnight_start_title'}
                unordered={'cc_categories','local_categories','overseas_categories','exclude_categories','include_channels'}
                changed=previous_projection!=(saved.split_midnight,saved.fill_programme_gaps) or any(
                    set(previous[key])!=set(current[key]) if key in unordered else previous[key]!=current[key] for key in export_keys)
                message='设置已保存；网页立即应用，新任务使用最新参数。'
                if changed:
                    if request.user.has_perm('web.add_task'):
                        task,_=enqueue('xml',user=request.user,params={'settings_update':timezone.now().isoformat()})
                        message+=f' XML 更新任务 #{task.pk} 已提交。'
                    else:
                        message+=' 导出设置已改变，请由有任务权限的管理员重新生成 XML。'
                messages.success(request,message)
                return redirect('admin:settings-center')
        return TemplateResponse(request,'console/settings.html',{**self.each_context(request),'title':'设置中心',
            'settings_form':form,'settings_sections':form.sections(),'schedule_summaries':summaries(),
            })

    def reorder_channels(self, request):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        self.require(request, 'web.change_channel')
        import json
        from django.core.signing import BadSignature
        from django.db import OperationalError
        from .channel_order import reorder
        try:
            data = json.loads(request.body)
            signed = reorder(request.user, data['token'], data['ids'])
        except (ValueError, KeyError, TypeError, BadSignature) as exc:
            message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else '排序凭证无效或已过期，请刷新页面。'
            return JsonResponse({'error': message}, status=409)
        except OperationalError:
            return JsonResponse({'error':'数据库正在处理其他修改，请稍后重试。'}, status=409)
        return JsonResponse({'token': signed, 'message':'频道顺序已保存。'})

    def xmltv_reorder(self, request):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        self.require(request, 'web.change_xmltvfeed')
        from django.core.signing import BadSignature
        from django.db import OperationalError
        from .xmltv_order import reorder
        try:
            data = json.loads(request.body or b'{}')
            signed, priorities = reorder(
                request.user, data.get('token'), data.get('ids')
            )
        except (ValueError, KeyError, TypeError, BadSignature):
            return JsonResponse(
                {'error': 'XMLTV 来源排序凭证无效或顺序已变化，请刷新页面后重试。'},
                status=409,
            )
        except OperationalError:
            return JsonResponse(
                {'error': '数据库正在处理其他修改，请稍后重试。'},
                status=409,
            )
        return JsonResponse({
            'token': signed,
            'priorities': priorities,
            'message': 'XMLTV 来源优先级已保存。',
        })

    def index(self, request, extra_context=None):
        self.require(request, 'web.view_channel')
        heartbeat = Path(settings.DATA_DIR) / 'worker-heartbeat'
        worker_alive = heartbeat.exists() and timezone.now().timestamp() - heartbeat.stat().st_mtime < 30
        today = timezone.localdate()
        from .options import options
        from .public_status import programme_counts
        current_options = options()
        enabled_channels = Channel.objects.filter(ineed=1, has_epg=1)
        enabled_ids = list(
            enabled_channels.order_by('sort_order', 'pk').values_list('pk', flat=True)
        )
        enabled_count = len(enabled_ids)
        today_counts = programme_counts(today)
        covered_count = sum(1 for pk in enabled_ids if str(pk) in today_counts)
        coverage_percent = round(covered_count * 100 / enabled_count, 1) if enabled_count else 0
        missing_channel_ids = [
            pk for pk in enabled_ids if str(pk) not in today_counts
        ][:3]
        missing_channels = (
            list(
                Channel.objects.filter(pk__in=missing_channel_ids)
                .order_by('sort_order', 'pk')
                .only('pk', 'name')
            )
            if missing_channel_ids else []
        )
        health = []
        sparse_programme_count = 0
        if request.user.has_perm('web.view_sourcehealth'):
            for metric in SourceHealth.objects.order_by('-checked_at')[:3]:
                health.append({'name': SOURCE_NAMES.get(metric.source_id, metric.source_id), 'metric': metric})
            sparse_limit = max(1, int(current_options['notification_sparse_programme_max'] or 1))
            sparse_programme_count = sum(
                1 for pk in enabled_ids
                if 1 <= today_counts.get(str(pk), 0) <= sparse_limit
            )
        xmltv_feeds = list(XmltvFeed.objects.all())
        xmltv_summary = {
            'total': len(xmltv_feeds),
            'enabled': sum(feed.enabled for feed in xmltv_feeds),
            'channels': sum(feed.channel_count for feed in xmltv_feeds),
            'programmes': sum(feed.programme_count for feed in xmltv_feeds),
            'errors': sum(bool(feed.last_error) for feed in xmltv_feeds),
        }
        recent_xmltv_feeds = sorted(
            xmltv_feeds,
            key=lambda feed: (
                1 if feed.last_error else 0,
                feed.last_updated.timestamp() if feed.last_updated else 0,
            ),
            reverse=True,
        )[:3]
        recent_changes = []
        if request.user.has_perm('web.view_changeset'):
            from .change_history import operation_label, operator_label
            recent_changes = list(
                ChangeSet.objects.select_related('user', 'undone_by').order_by('-pk')[:4]
            )
            for row in recent_changes:
                row.operation_label = operation_label(row.title)
                row.operator_label = operator_label(row)
                row.can_view = request.user.has_perms({
                    'web.view_' + entry['model']
                    for entry in (row.entries or [])
                    if isinstance(entry, dict) and entry.get('model')
                })
        from .git_push import config_status, config_summary
        git_push_ready, git_push_status = config_status(current_options)
        public_stats = (
            public_access_overview(today)
            if request.user.has_perm('web.view_webaccesslog')
            else None
        )
        failure_summary = None
        if request.user.has_perm('web.view_runtimeconfig'):
            from .failures import eligible as eligible_failures
            retryable = eligible_failures()
            now = timezone.now()
            failure_summary = {
                'retryable': retryable.count(),
                'due': retryable.filter(next_retry__lte=now).count(),
                'expired': CrawlFailure.objects.filter(
                    resolved=False,
                    program_date__lt=today,
                ).count(),
                'auto_retry': bool(current_options['auto_retry_failures']),
                'recent': list(
                    retryable.select_related('channel')
                    .order_by('-last_failed')[:3]
                ),
            }
        inspection_available = request.user.has_perms((
            'web.view_inspectionreport',
            'web.view_channel',
            'web.view_epg',
        ))
        inspection_report = None
        inspection_issue_count = 0
        inspection_summary = []
        if inspection_available:
            inspection_report = (
                InspectionReport.objects
                .only('pk', 'created_at', 'day', 'channel_count', 'summary')
                .first()
            )
            if inspection_report:
                raw_summary = (
                    inspection_report.summary
                    if isinstance(inspection_report.summary, dict)
                    else {}
                )
                items = []
                for label, count in raw_summary.items():
                    try:
                        value = int(count)
                    except (TypeError, ValueError):
                        continue
                    if value > 0:
                        items.append({'label': str(label), 'count': value})
                items.sort(key=lambda item: (-item['count'], item['label']))
                inspection_summary = items[:3]
                inspection_issue_count = sum(item['count'] for item in items)
        context = {
            'source_count': len([key for key in SOURCE_NAMES if key != 'xmltv']),
            'source_concurrency': current_options['source_concurrency'],
            'recent_source_health': health,
            'sparse_programme_count': sparse_programme_count,
            'today_coverage': {
                'covered': covered_count,
                'missing': max(0, enabled_count - covered_count),
                'enabled': enabled_count,
                'percent': coverage_percent,
            },
            'missing_channels': missing_channels,
            'xmltv_summary': xmltv_summary,
            'recent_xmltv_feeds': recent_xmltv_feeds,
            'recent_changes': recent_changes,
            'public_stats': public_stats,
            'failure_summary': failure_summary,
            'inspection_available': inspection_available,
            'inspection_report': inspection_report,
            'inspection_issue_count': inspection_issue_count,
            'inspection_summary': inspection_summary,
            'channel_count': Channel.objects.count(),
            'enabled_count': enabled_count,
            'catalog_count': Channel_list.objects.filter(is_alive=True).count(),
            'programme_count': Epg.objects.filter(program_date__gte=today).count(),
            'tasks': Task.objects.order_by('-pk')[:6], 'worker_alive': worker_alive,
            'sources': [(key,label) for key,label in SOURCE_NAMES.items() if key != 'xmltv'],
            'git_push_summary': config_summary(current_options),
            'git_push_ready': git_push_ready,
            'git_push_status': git_push_status,
        }
        return super().index(request, extra_context={**context, **(extra_context or {})})

    def operations(self, request):
        self.require(request, 'web.view_task')
        if request.method != 'GET':
            return HttpResponseNotAllowed(['GET'])
        from .git_push import config_status
        from .options import options
        current_opts = options()
        git_push_ready,_ = config_status(current_opts)
        from .categories import ordered_names
        from .channel_categories import all_names
        from .epg_override import PROBLEM_LABELS
        allowed = allowed_tasks(request.user)
        override_channels = []
        override_categories = []
        override_sources = []
        if 'epg_override' in allowed:
            override_channels = [
                {'pk': pk, 'name': name, 'tvg_name': tvg_name, 'tvg_id': tvg_id, 'source': source}
                for pk, name, tvg_name, tvg_id, source in Channel.objects.filter(
                    ineed=1, has_epg=1
                ).order_by('name', 'pk').values_list('pk', 'name', 'tvg_name', 'tvg_id', 'source')
            ]
            override_categories = ordered_names(
                all_names(), current_opts['category_navigation_order'])
            source_counts = {}
            for row in override_channels:
                if row['source']:
                    source_counts[row['source']] = source_counts.get(row['source'], 0) + 1
            registry_sources = source_registry()[0]
            override_sources = [
                {
                    'key': key,
                    'label': registry_sources[key].name if key in registry_sources
                    else SOURCE_NAMES.get(key, key),
                    'count': count,
                }
                for key, count in sorted(source_counts.items())
            ]
        override_menus = [
            {
                'key': 'categories',
                'input_name': 'categories',
                'summary': '选择分组',
                'search_placeholder': '搜索分组',
                'search_label': '搜索分组',
                'empty_text': '没有匹配的分组。',
                'options': [
                    {'value': name, 'label': name, 'meta': ''}
                    for name in override_categories
                ],
            },
            {
                'key': 'sources',
                'input_name': 'override_sources',
                'summary': '选择来源',
                'search_placeholder': '搜索来源名称或 ID',
                'search_label': '搜索来源',
                'empty_text': '没有匹配的来源。',
                'options': [
                    {
                        'value': row['key'],
                        'label': row['label'],
                        'meta': f"{row['key']} · {row['count']} 个频道",
                    }
                    for row in override_sources
                ],
            },
            {
                'key': 'problems',
                'input_name': 'problems',
                'summary': '选择异常类型',
                'search_placeholder': '',
                'search_label': '',
                'empty_text': '',
                'options': [
                    {'value': key, 'label': label, 'meta': key}
                    for key, label in PROBLEM_LABELS.items()
                ],
            },
            {
                'key': 'channels',
                'input_name': 'channel_ids',
                'summary': '选择频道',
                'search_placeholder': '搜索频道名、tvg-name 或 tvg-id',
                'search_label': '搜索频道',
                'empty_text': '没有匹配的频道。',
                'options': [
                    {
                        'value': row['pk'],
                        'label': row['name'],
                        'meta': ' · '.join(
                            value for value in (
                                row['tvg_name'],
                                row['tvg_id'] if row['tvg_id'] != row['tvg_name'] else '',
                            ) if value
                        ),
                    }
                    for row in override_channels
                ],
            },
        ]
        today = timezone.localdate()
        tasks = Task.objects.order_by('-pk')
        task_query = request.GET.get('q', '').strip()[:100]
        task_kind = request.GET.get('task_kind', '')
        task_status = request.GET.get('task_status', '')
        task_kinds = Task._meta.get_field('kind').choices
        if task_kind in {key for key, _ in task_kinds}:
            tasks = tasks.filter(kind=task_kind)
        if task_status in dict(Task.STATES):
            tasks = tasks.filter(status=task_status)
        if task_query:
            condition = (Q(summary__icontains=task_query) | Q(source__icontains=task_query)
                         | Q(params__icontains=task_query))
            if task_query.isdigit():
                condition |= Q(pk=int(task_query))
            tasks = tasks.filter(condition)
        task_page = paginate(request, tasks)
        return TemplateResponse(request, 'console/operations.html', {
            **self.each_context(request), 'title': '任务中心', 'opts': Task._meta,
            'tasks': task_page, 'rows': task_page,
            'task_query': task_query, 'selected_task_kind': task_kind,
            'selected_task_status': task_status, 'task_kinds': task_kinds,
            'task_states': Task.STATES,
            'sources': [(key,label) for key,label in SOURCE_NAMES.items() if key != 'xmltv'],
            'source_errors': source_registry()[1],
            'git_push_ready': git_push_ready,
            'override_menus': override_menus,
            'override_default_date': today.isoformat(),
            'override_today': today.isoformat(),
            'override_yesterday': (today - datetime.timedelta(days=1)).isoformat(),
            'override_three_days_start': (today - datetime.timedelta(days=2)).isoformat(),
        })

    def override_preview(self, request):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        self.require(request, 'web.add_task', 'web.change_channel')
        from .epg_override import parse_override_params, preview_override
        try:
            if request.content_type == 'application/json':
                data = json.loads(request.body or b'{}')
            else:
                data = request.POST
            if not hasattr(data, 'get'):
                raise ValueError
            result = preview_override(parse_override_params(data))
        except ValidationError as exc:
            return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
        except (ValueError, TypeError):
            return JsonResponse({'error': '预览参数无效，请刷新页面后重试。'}, status=400)
        return JsonResponse({'ok': True, **result})

    def start(self, request):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        kind = request.POST.get('kind')
        if kind not in TASK_PERMISSIONS:
            return JsonResponse({'error': '无效的任务类型'}, status=400)
        self.require(request, 'web.add_task', TASK_PERMISSIONS[kind])
        source = request.POST.get('source', '') if kind == 'catalog' else ''
        if source == 'xmltv':
            return JsonResponse({'error': '请使用“更新 XMLTV 来源”独立任务。'}, status=400)
        if source and source not in SOURCE_NAMES:
            return JsonResponse({'error': '无效的来源'}, status=400)
        params = {}
        if kind == 'push':
            from .git_push import config_status
            from .options import options
            current = options()
            ready, reason = config_status(current)
            if not ready:
                return JsonResponse({'error': reason}, status=400)
            params = {
                'automatic': False,
                'provider': current['git_push_provider'],
                'repository': f"{current['git_push_owner']}/{current['git_push_repo']}",
                'branch': current['git_push_branch'],
            }
        elif kind == 'epg_override':
            from .epg_override import parse_override_params
            try:
                params = parse_override_params(request.POST)
            except ValidationError as exc:
                return JsonResponse({'error': '；'.join(exc.messages)}, status=400)
        elif kind == 'catalog' and not source and request.POST.get('all_sources') == '1':
            params = {'all_sources': True}
        if kind == 'catalog' and (request.POST.get('source_picker') == '1' or 'sources' in request.POST):
            source = ''
            selected = request.POST.getlist('sources')
            if len(selected) != len(set(selected)) or any(key not in SOURCE_NAMES or key == 'xmltv' for key in selected):
                return JsonResponse({'error': '来源选择无效，请刷新页面后重试。'}, status=400)
            order = request.POST.get('source_order', '')
            if order:
                try:
                    ordered = json.loads(order)
                    if not isinstance(ordered, list) or any(not isinstance(key, str) for key in ordered) or len(ordered) != len(selected) or set(ordered) != set(selected):
                        raise ValueError
                    selected = ordered
                except (ValueError, TypeError):
                    return JsonResponse({'error': '来源顺序无效，请重新选择来源。'}, status=400)
            source = ''
            params = {'sources': selected} if selected else {'all_sources': True}
        task, created = enqueue(kind, source, request.user, params=params)
        messages.success(request, f'任务 #{task.pk} 已加入队列。' if created else f'同类任务 #{task.pk} 已在队列或运行中。')
        if not request.user.has_perm('web.view_task'):
            return redirect('admin:index')
        return redirect('admin:operation-detail', pk=task.pk)

    def task_detail(self, request, pk):
        self.require(request, 'web.view_task')
        task = get_object_or_404(Task, pk=pk)
        if request.method == 'POST':
            self.require(request, 'web.add_task', 'web.change_channel')
            if request.POST.get('action') != 'retry-failed' or task.kind != 'epg_override':
                return HttpResponseNotAllowed(['GET', 'POST'])
            failed_by_date = {}
            for row in (task.details or []):
                if (row.get('override') and row.get('status') == 'failed'
                        and isinstance(row.get('channel_id'), int)):
                    day = str(row.get('date') or (task.params or {}).get('date') or '')
                    if day:
                        failed_by_date.setdefault(day, []).append(row['channel_id'])
            if not failed_by_date:
                messages.error(request, '这次任务没有可重试的失败频道。')
                return redirect('admin:operation-detail', pk=task.pk)
            from .epg_override import parse_override_params
            retries = []
            try:
                for day, ids in sorted(failed_by_date.items()):
                    params = parse_override_params({
                        'date': day, 'scope': 'channels',
                        'channel_ids': list(dict.fromkeys(ids)), 'force': True,
                    })
                    retry, _ = enqueue('epg_override', user=request.user, params=params)
                    retries.append(retry)
            except ValidationError as exc:
                messages.error(request, '；'.join(exc.messages))
                return redirect('admin:operation-detail', pk=task.pk)
            messages.success(request, f'已提交 {len(retries)} 个失败日期重试任务。')
            return redirect('admin:operation-detail', pk=retries[0].pk)
        elif request.method != 'GET':
            return HttpResponseNotAllowed(['GET', 'POST'])
        from .options import options
        log_bytes=options()['task_log_bytes']
        log = ''
        try:
            with open(Path(settings.DATA_DIR) / 'tasks' / f'{task.pk}.log', 'rb') as stream:
                stream.seek(0, 2)
                stream.seek(max(0, stream.tell() - log_bytes))
                log = stream.read().decode('utf-8', errors='replace')
        except FileNotFoundError:
            log = '等待工作进程执行…' if task.status=='queued' else ('任务运行中，暂未写入日志。' if task.status=='running' else '任务已结束；日志文件不存在或已按保留策略清理。')
        except OSError:
            log = '无法读取任务日志，请检查 data/tasks 的目录权限或磁盘状态。'
        if request.GET.get('format') == 'json':
            response=JsonResponse({'status': task.status, 'label': task.get_status_display(), 'summary': task.summary, 'log': log, 'details': task.details})
            response['Cache-Control']='no-store'
            return response
        return TemplateResponse(request, 'console/task_detail.html', {
            **self.each_context(request), 'title': f'任务 #{task.pk}', 'task': task, 'log': log, 'log_kib':(log_bytes+1023)//1024,
            'task_poll_seconds':options()['task_poll_seconds'],
            'override_failed_count': sum(
                1 for row in (task.details or [])
                if row.get('override') and row.get('status') == 'failed'
                and isinstance(row.get('channel_id'), int)
            ) if task.kind == 'epg_override' else 0,
            'override_failed_dates': sorted({
                str(row.get('date') or (task.params or {}).get('date') or '')
                for row in (task.details or [])
                if row.get('override') and row.get('status') == 'failed'
                and isinstance(row.get('channel_id'), int)
            } - {''}) if task.kind == 'epg_override' else [],
        })

    def cancel(self, request, pk):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        self.require(request, 'web.change_task')
        from django.db import transaction
        with transaction.atomic():
            task=get_object_or_404(Task,pk=pk)
            now=timezone.now()
            cancelled=Task.objects.filter(pk=pk, status='queued').update(status='cancelled', finished_at=now, summary='已取消')
            if cancelled:
                from .scheduling import completed
                completed(task,now)
            Task.objects.filter(pk=pk, status='running').update(cancel_requested=True)
        return redirect('admin:operation-detail', pk=pk)

    def catalog_search(self, request):
        from .options import options
        self.require(request, 'web.view_channel_list')
        query = request.GET.get('q', '').strip()[:100]
        rows = Channel_list.objects.filter(is_alive=True)
        if query:
            from .catalog import search_catalog
            rows = search_catalog(rows,query)
        selected=request.GET.getlist('sources') or ([request.GET['source']] if request.GET.get('source') else [])
        if len(selected)>100:return JsonResponse({'error':'最多同时筛选 100 个来源。'},status=400)
        if selected:
            condition=Q(pk__in=[])
            for value in set(selected):
                if value.startswith('xmltv:') and value[6:].isdigit():
                    condition |= Q(source='xmltv',out_channel_id__startswith=value[6:]+':')
                elif value in SOURCE_NAMES:condition |= Q(source=value)
                else:return JsonResponse({'error':'来源筛选无效，请刷新后重试。'},status=400)
            rows=rows.filter(condition)
        from .xmltv import source_name
        return JsonResponse({'results': [
            {'id': r.pk, 'name': r.out_name, 'source': r.source, 'source_name': source_name(r.out_channel_id) if r.source == 'xmltv' else SOURCE_NAMES.get(r.source, r.source),
             'identifier': r.out_channel_id, 'category': r.category, 'logo': r.logo}
            for r in rows.order_by('out_name', 'source')[:options()['catalog_search_limit']]
        ]})

    def source_preview(self, request):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        self.require(request, 'web.view_channel', 'web.view_channel_list')
        import json
        from .catalog import parse_mapping_entries
        from .preview import preview, resolve_date
        message = '请从已配置来源或来源目录中选择有效频道。'
        try:
            data = json.loads(request.body)
            if not isinstance(data, dict):
                raise ValueError
            resolve_date(data.get('date'))
            if data.get('custom_id') is not None:
                self.require(request, 'web.change_channel')
                import re
                source, identifier = data.get('source'), data['custom_id']
                if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 285 or re.search(r'[<>\r\n]', identifier):
                    raise ValueError
                identifier = identifier.strip()
                name = str(data.get('name') or '自定义频道')[:100]
            elif data.get('catalog_id'):
                row = Channel_list.objects.filter(pk=int(data['catalog_id']), is_alive=True).first()
                if not row:
                    message = '该来源目录条目已下架，请刷新后从有效目录选择。'
                    raise ValueError
                source, identifier, name = row.source, row.out_channel_id, row.out_name
            else:
                channel = get_object_or_404(Channel, pk=int(data['channel_id']))
                source = data.get('source')
                matches = [value for key, value in parse_mapping_entries(channel.channel_id) if key == source]
                identifier = data.get('identifier') or (matches[0] if matches else None)
                name = channel.name
                if not identifier or identifier not in matches:
                    raise ValueError
            if source not in SOURCE_NAMES:
                if source:
                    message = (f'来源 {str(source)[:40]} 当前未加载，无法预览。'
                               '请更新频道来源 ID；旧目录可在“来源健康”页清理。')
                raise ValueError
        except (ValueError, TypeError, KeyError, ValidationError):
            return JsonResponse({'error': message}, status=400)
        kwargs={'date':data['date']} if data.get('date') is not None else {}
        result = preview(source, identifier, name, force=data.get('force') is True, **kwargs)
        return JsonResponse({**result, 'source': source, 'source_name': SOURCE_NAMES[source], 'identifier': identifier})

    def quick_channel(self, request, pk):
        self.require(request, 'web.change_channel')
        from django.db import transaction, OperationalError
        from .quick_edit import QuickChannelForm, revision, FIELDS
        saved, status = False, 200
        channel = get_object_or_404(Channel, pk=pk)
        current_revision = revision(channel)
        form = QuickChannelForm(instance=channel)
        if request.method == 'POST':
            try:
                with transaction.atomic():
                    channel = get_object_or_404(Channel.objects.select_for_update(), pk=pk)
                    current_revision = revision(channel)
                    if request.POST.get('_revision') != current_revision:
                        form = QuickChannelForm({key: getattr(channel, key) for key in FIELDS}, instance=channel)
                        form.is_valid()
                        form.add_error(None, '频道已在其他页面修改，已载入最新值，请重新编辑后保存。')
                        status = 409
                    else:
                        form = QuickChannelForm(request.POST, instance=channel)
                        if form.is_valid():
                            channel = form.save()
                            if form.has_changed() and request.user.has_perm('web.add_task'):
                                transaction.on_commit(lambda: enqueue('xml', user=request.user,
                                    params={'channel_id': channel.pk, 'revision': revision(channel)}), robust=True)
                            saved = True
            except OperationalError:
                form = QuickChannelForm(request.POST, instance=channel)
                form.is_valid()
                form.add_error(None, '数据库正在处理其他修改，请稍后重试。')
                status = 409
        elif request.method != 'GET':
            return HttpResponseNotAllowed(['GET', 'POST'])
        response = TemplateResponse(request, 'console/quick_channel.html', {'form': form, 'channel': channel,
            'revision': current_revision, 'saved': saved,
            'can_delete': request.user.has_perm('web.delete_channel')}, status=status)
        response['X-Frame-Options'] = 'SAMEORIGIN'
        return response

    def catalog(self, request):
        self.require(request, 'web.view_channel_list')
        from .forms import CatalogImportForm
        query = request.GET.get('q', '').strip()[:100]
        source = request.GET.get('source', '')
        rows = Channel_list.objects.filter(is_alive=True)
        if query:
            from .catalog import search_catalog
            rows = search_catalog(rows,query)
        if source:
            rows = rows.filter(source=source)
        error = ''
        if request.method == 'POST':
            self.require(request, 'web.add_channel', 'web.change_channel')
            form = CatalogImportForm(request.POST)
            if form.is_valid():
                selected = list(form.cleaned_data['selected'])
                if len(selected) > 500:
                    error = '一次最多选择 500 个条目。'
                else:
                    try:
                        result = import_catalog([r.pk for r in selected], form.cleaned_data['target'].pk if form.cleaned_data['target'] else None)
                        messages.success(request, f"已新建 {result['created']} 个频道，合并更新 {result['updated']} 个频道。")
                        return redirect('admin:web_channel_changelist')
                    except ValidationError as exc:
                        error = '；'.join(exc.messages)
            else:
                error = '请选择有效的来源频道和目标频道。'
        page = paginate(request, rows.order_by('normalized_name', 'source'))
        return TemplateResponse(request, 'console/catalog.html', {
            **self.each_context(request), 'title': '来源频道目录', 'page': page, 'query': query,
            'source': source, 'sources': SOURCE_NAMES.items(), 'error': error,
            'channels': Channel.objects.order_by('name'),
            'selected_ids': set(request.POST.getlist('selected')),
        })


console_site = ConsoleSite(name='admin')
