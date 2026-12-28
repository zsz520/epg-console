from django.contrib import admin, messages
from django.urls import reverse
from django.utils.html import format_html
from .models import Channel, Epg, Crawl_log, Channel_list, Task, XmltvFeed
from .console import console_site
from .forms import ChannelForm, ChannelListForm, XmltvFeedForm
from .tasks import enqueue
from .ordering import CHANNEL_ORDERING
from .pagination import PaginationAdminMixin
from django.contrib.auth.models import User, Group
from django.contrib.auth.admin import UserAdmin, GroupAdmin
from django import forms
from .models import ApiAccessKey


class ApiAccessKeyForm(forms.ModelForm):
    regenerate = forms.BooleanField(label='重置密钥', required=False,
        help_text='保存后旧密钥及其网页凭据立即失效，新密钥仅显示一次。')

    class Meta:
        model = ApiAccessKey
        fields = ('name','enabled','allow_diyp','allow_debug','allow_write')


@admin.register(ApiAccessKey, site=console_site)
class ApiAccessKeyAdmin(PaginationAdminMixin, admin.ModelAdmin):
    form = ApiAccessKeyForm
    list_display = ('name','fingerprint','enabled','allow_diyp','allow_debug','allow_write','created_at','last_used_at')
    list_filter = ('enabled','allow_diyp','allow_debug','allow_write')
    search_fields = ('name',)
    readonly_fields = ('fingerprint','created_at','last_used_at')
    fields = ('name','enabled','allow_diyp','allow_debug','allow_write','regenerate','fingerprint','created_at','last_used_at')

    def save_model(self, request, obj, form, change):
        secret = None
        if not change or form.cleaned_data.get('regenerate'):
            from .api_access import create_secret
            secret = create_secret(obj)
        super().save_model(request, obj, form, change)
        if secret:
            self.message_user(request, format_html('请立即保存新密钥（仅显示一次）：<code>{}</code>。推荐使用 X-API-Key 请求头。', secret))


class ChannelCategoryFilter(admin.SimpleListFilter):
    title='频道分类'
    parameter_name='sort__exact'

    def lookups(self,request,model_admin):
        from .channel_categories import all_names
        return [(name,name) for name in all_names()]

    def queryset(self,request,queryset):
        from .categories import filter_category
        return filter_category(queryset,sort=self.value() or '')


@admin.register(Channel, site=console_site)
class ChannelAdmin(PaginationAdminMixin, admin.ModelAdmin):
    form = ChannelForm
    change_form_template = 'admin/web/channel/change_form.html'
    list_display = ('display_number', 'logo_preview', 'name', 'tvg_id', 'tvg_name', 'sort', 'source', 'source_count', 'has_epg', 'ineed', 'recrawl', 'last_program_date', 'drag_handle', 'quick_edit')
    list_display_links = ('display_number',)
    list_editable = ('name', 'tvg_id', 'tvg_name', 'sort', 'source', 'has_epg', 'ineed', 'recrawl')
    change_list_template = 'admin/web/channel/change_list.html'
    list_filter = ('ineed', 'has_epg', 'source', ChannelCategoryFilter)
    search_fields = ('name', 'tvg_id', 'tvg_name', 'channel_id')
    pagination_ignored_lookup_params = ('per_page', 'category')
    ordering = CHANNEL_ORDERING
    save_on_top = True
    fieldsets = (
        ('频道信息', {'fields': ('name', 'tvg_id', 'tvg_name', 'sort', 'sort_order', 'logo')}),
        ('来源与匹配', {'fields': ('catalog_entries', 'source', 'channel_id'),
                   'description': '先从目录选择来源频道，再填写名称和匹配名。主来源留空时自动选用第一个来源。'}),
        ('抓取设置', {'fields': ('has_epg', 'ineed', 'recrawl', 'last_program_date')}),
        ('补充信息', {'fields': ('descr', 'remark', 'patten')}),
    )
    actions = ('change_groups', 'crawl_selected', 'override_selected', 'enable_selected', 'disable_selected')

    def changelist_view(self, request, extra_context=None):
        extra_context = {
            **(extra_context or {}),
            'title': '频道列表',
            'subtitle': '集中维护频道名称、来源、分组和节目状态。',
        }
        response = super().changelist_view(request, extra_context)
        if hasattr(response, 'context_data') and 'cl' in response.context_data:
            from .channel_order import token
            cl = response.context_data['cl']
            offset = 0 if cl.show_all else (cl.page_num - 1) * cl.list_per_page
            for number, obj in enumerate(cl.result_list, offset + 1):
                obj._list_number = number
            ids = [c.pk for c in cl.result_list]
            response.context_data['channel_order'] = {'ids': ids, 'token': token(request.user, ids), 'offset': offset}
            response.context_data['can_reorder'] = self.has_change_permission(request) and not request.GET.get('o')
            response.context_data['enabled_count'] = self.model.objects.filter(ineed=1, has_epg=1).count()
            response.context_data['channel_count'] = self.model.objects.count()
            params = request.GET.copy()
            params.pop('o', None)
            response.context_data['manual_order_url'] = '?' + params.urlencode()
        return response

    @admin.action(description='批量修改分组', permissions=['change'])
    def change_groups(self, request, queryset):
        from django.core import signing
        from django.core.exceptions import PermissionDenied, ValidationError
        from django.http import HttpResponseRedirect
        from django.template.response import TemplateResponse
        from .channel_groups import GroupForm, token_for, load, apply, LIMIT
        if not self.has_change_permission(request):
            raise PermissionDenied
        token = request.POST.get('group_token')
        try:
            rows = load(token, request.user) if token else list(queryset.order_by('pk')[:LIMIT+1])
            if not rows or len(rows) > LIMIT:
                raise ValidationError(f'每次请选择 1–{LIMIT} 个频道。')
            token = token or token_for(rows, request.user)
        except (ValidationError, signing.BadSignature) as exc:
            self.message_user(request, '确认已失效，请重新选择。' if isinstance(exc, signing.BadSignature) else '；'.join(exc.messages), messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())
        confirmed = request.POST.get('confirm_groups') == '1'
        form = GroupForm(request.POST if confirmed else None)
        error = ''
        if confirmed and form.is_valid():
            try:
                count = apply(token, request.user, form.cleaned_data)
                self.message_user(request, f'已修改 {count} 个频道的分组。', messages.SUCCESS)
                return HttpResponseRedirect(request.get_full_path())
            except ValidationError as exc:
                error = '；'.join(exc.messages)
        return TemplateResponse(request, 'admin/web/channel/bulk_groups.html', {
            **self.admin_site.each_context(request), 'opts': self.model._meta,
            'title': '批量修改分组', 'form': form, 'rows': rows[:100],
            'selected_count': len(rows), 'first_id': rows[0].pk,
            'group_token': token, 'error': error,
        })

    @admin.display(description='序号', ordering='sort_order')
    def display_number(self, obj):
        return format_html('<span class="channel-number">{}</span>', getattr(obj, '_list_number', '—'))

    @admin.display(description='台标')
    def logo_preview(self, obj):
        from django.templatetags.static import static
        placeholder = static('console/channel-placeholder.svg')
        return format_html(
            '<img class="channel-list-logo" src="{}" data-logo-fallback="{}" '
            'width="48" height="32" loading="lazy" referrerpolicy="no-referrer" alt="{}台标">',
            obj.logo or placeholder, placeholder, obj.name)

    @admin.display(description='拖动')
    def drag_handle(self, obj):
        return format_html('<button type="button" class="channel-drag-handle" data-channel-id="{}" data-group="{}" aria-label="拖动排序：{}" title="按住拖动调整组内顺序，也可用上下方向键">⠿</button>', obj.pk, obj.primary_category, obj.name)

    @admin.display(description='快捷操作')
    def quick_edit(self, obj):
        return format_html('<button type="button" class="channel-quick-edit" data-quick-url="{}" data-channel-name="{}">编辑 / 补全</button>',
            reverse('admin:quick-channel', args=[obj.pk]), obj.name)

    def channel_navigation(self, request, object_id):
        from copy import copy
        from urllib.parse import urlencode
        from django.http import QueryDict
        from django.contrib.admin.options import IncorrectLookupParameters
        filters = request.GET.get('_changelist_filters', '')
        list_request = copy(request)
        list_request.method = 'GET'
        list_request.GET = QueryDict(filters)
        navigation = {'previous': None, 'next': None, 'position': None, 'total': 0}
        try:
            changelist = self.get_changelist_instance(list_request)
            rows = list(changelist.queryset.values_list('pk', 'name'))
        except IncorrectLookupParameters:
            return navigation
        navigation['total'] = len(rows)
        position = next((i for i, row in enumerate(rows) if str(row[0]) == str(object_id)), None)
        if position is None:
            return navigation
        navigation['position'] = position + 1
        for direction, index in [('previous', position - 1), ('next', position + 1)]:
            if 0 <= index < len(rows):
                pk, name = rows[index]
                url = reverse('admin:web_channel_change', args=[pk])
                if filters:
                    url += '?' + urlencode({'_changelist_filters': filters})
                navigation[direction] = {'url': url, 'name': name}
        return navigation

    def change_view(self, request, object_id, form_url='', extra_context=None):
        navigation = self.channel_navigation(request, object_id)
        # Capture neighbours before a save can change the current filter/order.
        request._channel_navigation = navigation
        return super().change_view(request, object_id, form_url,
            {**(extra_context or {}), 'channel_navigation': navigation})

    def response_change(self, request, obj):
        response = super().response_change(request, obj)
        direction = request.POST.get('_channel_direction')
        navigation = getattr(request, '_channel_navigation', {})
        neighbour = navigation.get(direction) if direction in ('previous', 'next') else None
        if neighbour:
            from django.http import HttpResponseRedirect
            return HttpResponseRedirect(neighbour['url'])
        return response

    def get_changelist_form(self, request, **kwargs):
        names = dict((str(pk), name) for pk, name in XmltvFeed.objects.values_list('pk', 'name'))
        from .channel_categories import all_names
        categories = tuple(all_names())
        class RequestChannelListForm(ChannelListForm):
            xmltv_names = names
            available_categories = categories
        return RequestChannelListForm

    def get_queryset(self, request):
        from .categories import filter_category
        return filter_category(super().get_queryset(request), request.GET.get('category', ''))

    def lookup_allowed(self, lookup, value, request=None):
        return lookup == 'category' or super().lookup_allowed(lookup, value, request)

    @admin.display(description='来源数')
    def source_count(self, obj):
        return obj.channel_id.count('<')

    @admin.action(description='抓取选中频道的节目单', permissions=['change'])
    def crawl_selected(self, request, queryset):
        if not request.user.has_perm('web.add_task'):
            self.message_user(request, '没有提交任务的权限。', messages.ERROR)
            return
        task, _ = enqueue('epg', user=request.user, params={'channel_ids': list(queryset.values_list('pk', flat=True))})
        self.message_user(request, format_html('已提交任务 <a href="{}">#{}</a>。', reverse('admin:operation-detail', args=[task.pk]), task.pk))

    @admin.action(description='覆盖重抓选中频道（今天）', permissions=['change'])
    def override_selected(self, request, queryset):
        if not request.user.has_perm('web.add_task'):
            self.message_user(request, '没有提交任务的权限。', messages.ERROR)
            return
        from django.utils import timezone
        from django.core.exceptions import ValidationError
        from .epg_override import parse_override_params
        rows = list(queryset.filter(ineed=1, has_epg=1))
        if not rows:
            self.message_user(request, '所选频道均未启用节目抓取。', messages.ERROR)
            return
        try:
            params = parse_override_params({
                'date': timezone.localdate().isoformat(), 'scope': 'channels',
                'channel_ids': [row.pk for row in rows], 'force': True,
            })
        except ValidationError as exc:
            self.message_user(request, '；'.join(exc.messages), messages.ERROR)
            return
        task, _ = enqueue('epg_override', user=request.user, params=params)
        self.message_user(request, format_html(
            '已提交今天的覆盖重抓任务 <a href="{}">#{}</a>（{} 个频道，失败保留旧数据）。',
            reverse('admin:operation-detail', args=[task.pk]), task.pk, len(rows)))

    @admin.action(description='启用选中频道', permissions=['change'])
    def enable_selected(self, request, queryset):
        from .change_history import bulk_change
        from django.db import transaction
        from .models import ChannelEmptyDay, ChannelFailureDay
        with transaction.atomic():
            reset_ids=list(queryset.exclude(ineed=1,has_epg=1).values_list('pk',flat=True))
            bulk_change(queryset, ['ineed','has_epg'], lambda: queryset.update(ineed=1, has_epg=1))
            ChannelEmptyDay.objects.filter(channel_id__in=reset_ids).delete()
            ChannelFailureDay.objects.filter(channel_id__in=reset_ids).delete()
            self._queue_deleted_channels_export(request)

    @admin.action(description='停用选中频道', permissions=['change'])
    def disable_selected(self, request, queryset):
        from .change_history import bulk_change
        from django.db import transaction
        with transaction.atomic():
            bulk_change(queryset, ['ineed'], lambda: queryset.update(ineed=0))
            self._queue_deleted_channels_export(request)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        exported_fields = {'name', 'tvg_id', 'tvg_name', 'sort', 'logo', 'has_epg', 'ineed', 'source', 'channel_id'}
        if (not change or exported_fields.intersection(form.changed_data)) and request.user.has_perm('web.add_task'):
            from django.db import transaction
            from .quick_edit import revision
            transaction.on_commit(lambda: enqueue('xml', user=request.user, params={'channel_id': obj.pk, 'revision': revision(obj)}), robust=True)
            self.message_user(request, '频道已保存，XML 更新任务已加入队列。')

    def _queue_deleted_channels_export(self, request):
        if request.user.has_perm('web.add_task'):
            from django.db import transaction
            transaction.on_commit(lambda: enqueue('xml', user=request.user), robust=True)

    def delete_model(self, request, obj):
        super().delete_model(request, obj)
        self._queue_deleted_channels_export(request)

    def delete_queryset(self, request, queryset):
        super().delete_queryset(request, queryset)
        self._queue_deleted_channels_export(request)


@admin.register(XmltvFeed, site=console_site)
class XmltvFeedAdmin(PaginationAdminMixin, admin.ModelAdmin):
    list_display = ('drag_handle', 'name', 'priority', 'enabled', 'diyp_fallback_enabled', 'schedule_display', 'channel_count', 'programme_count', 'last_updated', 'last_error')
    list_display_links = ('name',)
    list_editable = ('priority',)
    ordering = ('priority', 'pk')
    change_list_template = 'admin/web/xmltvfeed/change_list.html'
    list_filter = ('enabled', 'diyp_fallback_enabled')
    search_fields = ('name',)
    readonly_fields = ('schedule_preview', 'channel_count', 'programme_count', 'last_updated', 'last_error')
    form = XmltvFeedForm
    fields = ('name', 'url', 'priority', 'user_agent', 'github_acceleration_enabled', 'github_accelerators', 'diyp_fallback_enabled', 'enabled', 'schedule_mode', 'schedule_times', 'schedule_interval_value', 'schedule_interval_unit',
              'schedule_preview', 'channel_count', 'programme_count', 'last_updated', 'last_error')
    actions = ('refresh_selected',)

    @admin.display(description='拖动')
    def drag_handle(self, obj):
        return format_html(
            '<button type="button" class="channel-drag-handle xmltv-drag-handle" '
            'data-feed-id="{}" data-priority="{}" aria-label="拖动排序：{}" '
            'title="拖动调整兜底优先级">⠿</button>',
            obj.pk, obj.priority, obj.name,
        )

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        if hasattr(response, 'context_data') and 'cl' in response.context_data:
            from .xmltv_order import token
            cl = response.context_data['cl']
            ids = [row.pk for row in cl.result_list]
            response.context_data['xmltv_order'] = {
                'ids': ids,
                'token': token(request.user, ids),
            }
            response.context_data['can_reorder'] = (
                self.has_change_permission(request)
                and not request.GET.get('o')
            )
            response.context_data['feed_count'] = self.model.objects.count()
            response.context_data['enabled_feed_count'] = (
                self.model.objects.filter(enabled=True).count()
            )
            params = request.GET.copy()
            params.pop('o', None)
            params.pop('p', None)
            query = params.urlencode()
            response.context_data['manual_order_url'] = (
                request.path + (f'?{query}' if query else '')
            )
        return response

    @staticmethod
    def _interval_label(seconds):
        unit = next((value for value in (86400, 3600, 60) if seconds % value == 0), 1)
        unit_name = {86400: '天', 3600: '小时', 60: '分钟', 1: '秒'}[unit]
        return f'每 {seconds // unit} {unit_name}'

    @admin.display(description='自动更新时间')
    def schedule_display(self, obj):
        from .runtime_config import get_config
        from .scheduling import parse_times
        config = get_config()
        if not obj.enabled:
            return '来源自动更新已关闭'
        if not config.auto_xmltv:
            return '全局 XMLTV 自动更新已关闭'
        if obj.schedule_mode == 'inherit':
            mode, seconds, times = config.xmltv_schedule_mode, config.xmltv_interval_seconds, config.xmltv_schedule_times
            label = '跟随全局：'
        else:
            mode, seconds, times = obj.schedule_mode, obj.schedule_interval_seconds or config.xmltv_interval_seconds, obj.schedule_times
            label = '单独：'
        if mode == 'daily':
            return label + '每天 ' + ', '.join(parse_times(times))
        return label + self._interval_label(seconds) + '更新'

    @admin.display(description='计划说明')
    def schedule_preview(self, obj):
        from django.utils import timezone
        from .runtime_config import get_config
        if not obj.enabled:
            return '此 XMLTV 来源的自动更新已关闭。'
        if not get_config().auto_xmltv:
            return '全局 XMLTV 自动更新总开关已关闭，所有来源的自动计划暂停。'
        if not obj.pk or obj.schedule_mode == 'inherit':
            return '此来源跟随全局计划。保存后由后台工作进程写入下一次执行时间。'
        if obj.schedule_next_run:
            return f'下一次计划执行：{timezone.localtime(obj.schedule_next_run):%Y-%m-%d %H:%M:%S}'
        return '计划将在后台工作进程下一轮检查时初始化。'

    def get_form(self, request, obj=None, **kwargs):
        from .runtime_config import get_config
        form = super().get_form(request, obj, **kwargs)
        config = get_config()
        mode = form.base_fields['schedule_mode']
        choices = list(mode.choices)
        global_schedule = (', '.join(config.xmltv_schedule_times.split(','))
                           if config.xmltv_schedule_mode == 'daily'
                           else self._interval_label(config.xmltv_interval_seconds))
        mode.choices = [
            (value, f'{label} · {global_schedule}' if value == 'inherit' else label)
            for value, label in choices
        ]
        return form

    def delete_model(self, request, obj):
        feed_id = obj.pk
        Channel_list.objects.filter(source='xmltv', out_channel_id__startswith=f'{obj.pk}:').update(is_alive=False)
        super().delete_model(request, obj)
        from .xmltv import remove_history
        remove_history(feed_id)

    def delete_queryset(self, request, queryset):
        ids = list(queryset.values_list('pk', flat=True))
        for pk in ids:
            Channel_list.objects.filter(source='xmltv', out_channel_id__startswith=f'{pk}:').update(is_alive=False)
        super().delete_queryset(request, queryset)
        from .xmltv import remove_history
        for pk in ids:
            remove_history(pk)

    def save_model(self, request, obj, form, change):
        from django.db import transaction
        super().save_model(request, obj, form, change)
        if form.changed_data and {'schedule_mode', 'schedule_times', 'schedule_interval_value', 'schedule_interval_unit'} & set(form.changed_data):
            type(obj).objects.filter(pk=obj.pk).update(schedule_signature='', schedule_next_run=None)
        if not obj.enabled:
            Channel_list.objects.filter(source='xmltv', out_channel_id__startswith=f'{obj.pk}:').update(is_alive=False)
        elif request.user.has_perm('web.add_task'):
            transaction.on_commit(lambda: enqueue('xmltv', user=request.user, params={'feed_ids': [obj.pk]}), robust=True)
            self.message_user(request, '来源已保存，更新文件与频道目录任务已加入队列；完成后在频道编辑中选择 XMLTV 文件来源。')

    class Media:
        js = ('console/xmltv-feed-schedule.js',)

    @admin.action(description='更新选中 XMLTV 文件与频道目录', permissions=['change'])
    def refresh_selected(self, request, queryset):
        if not request.user.has_perm('web.add_task'):
            self.message_user(request, '没有提交任务的权限。', messages.ERROR)
            return
        ids = list(queryset.filter(enabled=True).values_list('pk', flat=True))
        if not ids:
            self.message_user(request, '请选择已启用的 XMLTV 来源。', messages.WARNING)
            return
        task, _ = enqueue('xmltv', user=request.user, params={'feed_ids': ids})
        self.message_user(request, format_html('已提交 XMLTV 更新任务 <a href="{}">#{}</a>。', reverse('admin:operation-detail', args=[task.pk]), task.pk))


@admin.register(Channel_list, site=console_site)
class ChannelListAdmin(PaginationAdminMixin, admin.ModelAdmin):
    list_display = ('out_name', 'source', 'out_channel_id', 'category', 'is_alive', 'inner_name', 'update_date')
    list_filter = ('source', 'is_alive', 'category')
    search_fields = ('out_name', 'out_channel_id', 'normalized_name')
    readonly_fields = ('normalized_name','regions')
    actions = ('add_as_one_channel', 'add_as_separate_channels')

    def get_search_results(self,request,queryset,search_term):
        from .catalog import search_catalog
        return search_catalog(queryset,search_term),False

    def has_import_channels_permission(self, request):
        return request.user.has_perm('web.add_channel') and request.user.has_perm('web.change_channel_list')

    @admin.action(description='合并新增为一个频道', permissions=['import_channels'])
    def add_as_one_channel(self, request, queryset):
        return self.add_selected_channels(request, queryset, 'merge')

    @admin.action(description='每条分别新增频道', permissions=['import_channels'])
    def add_as_separate_channels(self, request, queryset):
        return self.add_selected_channels(request, queryset, 'separate')

    def add_selected_channels(self, request, queryset, mode):
        from django.core import signing
        from django.core.exceptions import PermissionDenied, ValidationError
        from django.db import IntegrityError, OperationalError
        from django.http import HttpResponseRedirect
        from django.template.response import TemplateResponse
        from .catalog_additions import checked_rows, selection_token, load_selection, AdditionForm, plan, apply, LIMIT
        if not self.has_import_channels_permission(request):
            raise PermissionDenied
        token = request.POST.get('selection_token')
        try:
            if token:
                rows = load_selection(token, mode, request.user)
            else:
                rows = checked_rows(list(queryset.values_list('pk', flat=True)[:LIMIT+1]))
                token = selection_token(rows, mode, request.user)
        except (ValidationError, signing.BadSignature) as exc:
            message = '确认已失效，请重新选择频道。' if isinstance(exc, signing.BadSignature) else '；'.join(exc.messages)
            self.message_user(request, message, messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())
        confirmed = request.POST.get('confirm_add') == '1'
        form = AdditionForm(mode, rows, request.POST if confirmed else None)
        preview, error = [], ''
        if not confirmed or form.is_valid():
            values = form.cleaned_data if confirmed else {name: field.initial for name, field in form.fields.items()}
            try:
                preview = plan(rows, mode, values)
                if confirmed:
                    created = apply(token, mode, request.user, values)
                    self.message_user(request, f'已新增 {len(created)} 个频道，已有频道保持不变，可到频道列表查看。', messages.SUCCESS)
                    return HttpResponseRedirect(request.get_full_path())
            except ValidationError as exc:
                error = '；'.join(exc.messages)
            except signing.BadSignature:
                error = '确认已失效，请返回目录重新选择。'
            except (IntegrityError, OperationalError):
                error = '频道数据正在被其他操作修改，本批次未新增，请返回目录重新选择。'
        return TemplateResponse(request, 'admin/web/channel_list/add_channels.html', {
            **self.admin_site.each_context(request), 'opts': self.model._meta,
            'title': '合并新增为一个频道' if mode=='merge' else '每条分别新增频道',
            'mode': mode, 'form': form, 'rows': rows[:100], 'selected_count': len(rows),
            'preview': preview[:100], 'new_count': 1 if mode=='merge' else len(rows),
            'selection_token': token, 'first_id': rows[0].pk,
            'action_name': 'add_as_one_channel' if mode=='merge' else 'add_as_separate_channels',
            'error': error,
        })


@admin.register(Epg, site=console_site)
class EpgAdmin(PaginationAdminMixin, admin.ModelAdmin):
    change_list_template='admin/web/epg/change_list.html'
    list_display = ('channel_id', 'title', 'program_date', 'starttime', 'endtime', 'source')
    list_filter = ('source', 'program_date')
    date_hierarchy = 'program_date'
    search_fields = ('title', 'channel_id')
    def get_list_display(self,request):
        from .options import options
        from .text_processing import display_text
        opts=options()
        @admin.display(description='节目名称',ordering='title')
        def program_title(obj):
            return display_text(obj.title,opts)
        return ('channel_id',program_title,'program_date','starttime','endtime','source')


@admin.register(Crawl_log, site=console_site)
class CrawlLogAdmin(PaginationAdminMixin, admin.ModelAdmin):
    list_display = ('dt', 'level', 'msg')
    list_filter = ('level',)
    search_fields = ('msg',)
    ordering = ('-pk',)


@admin.register(Task, site=console_site)
class TaskAdmin(PaginationAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'kind', 'source_scope', 'status', 'summary', 'created_at', 'finished_at')
    list_filter = ('kind', 'status')
    ordering = ('-pk',)
    readonly_fields = [f.name for f in Task._meta.fields] + ['source_scope']

    @admin.display(description='来源 / 执行顺序')
    def source_scope(self, obj):
        return obj.source_label

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class ConsoleUserAdmin(PaginationAdminMixin, UserAdmin):
    pass


class ConsoleGroupAdmin(PaginationAdminMixin, GroupAdmin):
    pass


console_site.register(User, ConsoleUserAdmin)
console_site.register(Group, ConsoleGroupAdmin)

