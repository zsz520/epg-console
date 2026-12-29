from django import forms
from .forms import RuntimeConfigForm
from .options import REMOVED_OPTIONS, options
from .models import Channel

CUSTOM_OPTIONS={'preview_past_days','preview_future_days','backup_time','cleanup_time','failure_retry_batch_size',
                'export_include_placeholder','export_include_logos','export_include_descriptions','export_generator_info_url',
                'export_display_name','public_show_logos',
                'public_show_empty_categories','task_poll_seconds',
                'gap_filler_title','fill_midnight_start','midnight_start_title'}
ACCESS_OPTIONS={'diyp_rate_limit_enabled','diyp_rate_limit_per_minute','diyp_key_required',
                'debug_api_enabled','debug_rate_limit_per_minute',
                'public_stale_hours','public_coverage_gap_minutes','auto_disable_empty_channels'}
PUBLIC_CONTENT_OPTIONS={'public_show_notice','public_notice_title','public_notice_text',
                        'public_show_footer','public_footer_text','public_show_admin_link',
                        'public_admin_link_label','public_search_placeholder','public_search_button',
                        'public_empty_text','public_detail_note'}

# key, label, min/max or text marker, section
SPECS=[
 ('epg_prefix','节目接口与 XML 访问路径','prefix',40,'访问路径'),
 ('web_prefix','前台页面访问路径','prefix',40,'访问路径'),
 ('admin_prefix','管理后台访问路径','prefix',40,'访问路径'),
 ('source_concurrency','同时抓取的来源数',1,8,'抓取并发'),
 ('category_navigation_order','分组显示顺序','ordered_categories',10000,'分组导航'),
 ('public_visible_categories','向访客显示的分组','visible_categories',None,'分组导航'),
 ('public_columns_desktop','电脑端显示列与顺序','columns',None,'前台显示列'),
 ('public_columns_mobile','手机端显示列与顺序','columns',None,'前台显示列'),
 ('notification_enabled','启用异常通知','bool',None,'异常通知'),
 ('notification_webhook_url','Webhook 地址','webhook',2000,'异常通知'),
 ('notification_source_failures','来源连续失败阈值（次）',1,1000,'异常通知'),
 ('notification_missing_count','无节目频道数阈值（个）',0,100000,'异常通知'),
 ('notification_missing_percent','无节目频道占比阈值（%）',0,100,'异常通知'),
 ('notification_sparse_programme_max','单日节目过少通知阈值（条，0 关闭）',0,100,'异常通知'),
 ('notification_missing_after','每日检查节目异常的开始时间','time',None,'异常通知'),
 ('notification_backup_failed','完整备份失败时通知','bool',None,'异常通知'),
 ('notification_reminder_minutes','异常持续提醒间隔（分钟，0 不重复提醒）',0,10080,'异常通知'),
 ('notification_recovery','异常恢复时通知','bool',None,'异常通知'),
 ('diyp_rate_limit_enabled','启用 DIYP 按 IP 限流','bool',None,'接口访问控制'),
 ('diyp_rate_limit_per_minute','DIYP 每个 IP 每分钟最大请求数',1,100000,'接口访问控制'),
 ('diyp_key_required','DIYP 必须使用访问密钥','bool',None,'接口访问控制'),
 ('debug_api_enabled','启用 AI 调试 API','bool',None,'接口访问控制'),
 ('debug_rate_limit_per_minute','AI 调试 API 每密钥每分钟最大请求数',1,100000,'接口访问控制'),
 ('public_stale_hours','首页多久未成功抓取视为过期（小时）',1,8760,'网页与后台'),
 ('public_coverage_gap_minutes','首页全天覆盖允许的最大空档（分钟）',0,180,'网页与后台'),
 ('auto_disable_empty_channels','连续 5 天确认无节目后关闭“是否有节目表”','bool',None,'节目与导出'),
 ('auto_disable_failed_channels','连续抓取失败后自动停用频道','bool',None,'节目与导出'),
 ('auto_disable_failure_days','连续失败自然日（天）',1,31,'节目与导出'),
 ('auto_disable_failure_count','每日连续失败次数（次）',1,1000,'节目与导出'),
 ('access_log_enabled','记录访问日志','bool',None,'访问日志'),
 ('access_log_retention_days','访问日志保留天数',1,365,'访问日志'),
 ('access_log_max_rows','访问日志保留条数',1000,200000,'访问日志'),
 ('diyp_pretty_json','DIYP 默认格式化 JSON','bool',None,'接口访问控制'),
 ('diyp_info_url','DIYP 信息地址（url，留空为站点首页）','url',500,'接口访问控制'),
 ('diyp_enabled','启用 DIYP 接口','bool',None,'接口访问控制'),
 ('diyp_regex_enabled','DIYP 使用本频道正则匹配','bool',None,'接口访问控制'),
 ('diyp_fuzzy_enabled','启用 DIYP 模糊匹配','bool',None,'接口访问控制'),
 ('diyp_xmltv_fallback','DIYP 使用 XMLTV 节目单兜底','bool',None,'接口访问控制'),
 ('diyp_default_logo_enabled','DIYP 未命中台标时使用默认台标','bool',None,'接口访问控制'),
 ('diyp_normalize_enabled','启用 DIYP 频道名称统一清理','bool',None,'DIYP 名称清理'),
 ('diyp_normalize_uppercase','将英文转为大写','bool',None,'DIYP 名称清理'),
 ('diyp_normalize_whitespace','移除名称中的空白字符','bool',None,'DIYP 名称清理'),
 ('diyp_normalize_remove_terms','需要移除的文字（每行一个）','lines',5000,'DIYP 名称清理'),
 ('diyp_normalize_replacements','文字替换规则（每行一条）','lines',10000,'DIYP 名称清理'),
 ('diyp_normalize_format_tags','清理方括号、码率及分辨率标记','bool',None,'DIYP 名称清理'),
 ('diyp_normalize_cctv','启用 CCTV 特殊名称整理','bool',None,'DIYP 名称清理'),
 ('catalog_bootstrap_new_sources','新来源首次自动抓取目录','bool',None,'频道列表自动抓取'),
 ('catalog_retry_failed_on_restart','重启后重试首次目录抓取失败的来源','bool',None,'频道列表自动抓取'),
 ('catalog_refresh_on_restart','每次重启刷新频道目录','bool',None,'频道列表自动抓取'),
 ('catalog_sources','自动刷新来源范围','sources',None,'频道列表自动抓取'),
 ('catalog_retries','单个来源目录最大尝试次数',1,5,'频道列表自动抓取'),
 ('catalog_retry_delay_seconds','目录失败重试等待（秒）',0,60,'频道列表自动抓取'),
 ('catalog_task_timeout_seconds','频道目录整批任务超时（秒）',10,86400,'频道列表自动抓取'),
 ('xmltv_task_timeout_seconds','XMLTV 整批更新任务超时（秒）',10,86400,'XMLTV 来源抓取'),
 ('xmltv_source_timeout_seconds','单个 XMLTV 文件更新超时（秒）',5,3600,'XMLTV 来源抓取'),
 ('auto_retry_failures','自动补抓失败项','bool',None,'失败补抓'),
 ('failure_retry_minutes','失败后等待多少分钟补抓',1,1440,'失败补抓'),
 ('failure_retry_rounds','每项最多自动补抓轮数',1,10,'失败补抓'),
 ('failure_retry_batch_size','自动补抓每批最多处理项数',1,500,'失败补抓'),
 ('quality_check','启用节目完整性保护','bool',None,'节目完整性'),
 ('quality_min_percent','新节目至少为原条数的百分比',1,100,'节目完整性'),
 ('quality_min_old_count','至少有多少条旧节目才进行检查',1,1000,'节目完整性'),
 ('quality_gap_minutes','允许的最长空缺分钟（0 不检查）',0,1440,'节目完整性'),
 ('auto_backup','每天自动完整备份','bool',None,'备份与清理'),
 ('backup_time','每日备份时间（北京时间）','time',None,'备份与清理'),
 ('cleanup_time','每日清理时间（北京时间，可留空）','time',None,'备份与清理'),
 ('backup_keep','自动清理时保留多少份备份',1,100,'备份与清理'),
 ('auto_cleanup','每天自动清理旧日志与缓存','bool',None,'备份与清理'),
 ('cleanup_log_days','任务日志和抓取日志保留天数',1,365,'备份与清理'),
 ('cleanup_cache_days','节目预览缓存保留天数',1,30,'备份与清理'),
 ('daily_first_full_refresh','每天首次抓取时重抓全部节目','bool',None,'抓取与历史'),
 ('enable_recrawl','启用已有节目重新获取（总开关）','bool',None,'抓取与历史'),
 ('tvmao_fetch_descriptions','抓取电视猫节目简介','bool',None,'抓取与历史'),
 ('traditional_to_simplified','节目标题、简介繁体转简体','bool',None,'节目与导出'),
 ('crawl_days','抓取未来天数',1,31,'抓取与历史'),('export_days','导出天数（含今天）',1,31,'抓取与历史'),
 ('recrawl_days','重新抓取天数',1,31,'抓取与历史'),('retries','单来源整轮抓取轮数',1,10,'抓取与历史'),
 ('retry_delay_seconds','统一重试等待（秒）',0,30,'抓取与历史'),
 ('refresh_existing','每轮重抓前 N 天已存在节目','bool',None,'抓取与历史'),
 ('fetch_previous_day','分割模式下补抓缺失的前一日跨日衔接','bool',None,'抓取与历史'),
 ('fallback','失败后尝试其他已配置来源','bool',None,'抓取与历史'),
 ('gap_filler_title','其他空档补全节目名','text',100,'任务超时与统一处理'),
 ('fill_midnight_start','补齐凌晨首档缺失','bool',None,'任务超时与统一处理'),
 ('midnight_start_title','凌晨首档补全节目名','text',100,'任务超时与统一处理'),
 ('code_update_github_accelerators','代码升级 GitHub 加速前缀','lines',None,'任务超时与统一处理'),
 ('enable_retention','启用历史节目自动清理','bool',None,'抓取与历史'),('retain_days','历史节目保留天数',1,3650,'抓取与历史'),
 ('title_suffix','节目标题附加文字','text',200,'节目与导出'),('description_suffix','节目描述附加文字','text',1000,'节目与导出'),
 ('all_filename','总表导出文件名','file',None,'节目与导出'),
 ('export_display_name','XML 频道显示名称','display_name',None,'节目与导出'),
 ('export_include_logos','XML 中导出频道台标','bool',None,'节目与导出'),
 ('export_include_descriptions','XML 中导出节目描述','bool',None,'节目与导出'),
 ('export_generator_info_url','XML 生成器网址（可选，默认留空）','url',500,'节目与导出'),
 ('export_include_placeholder','XML 中导出 noepg 占位频道','bool',None,'节目与导出'),
 ('cc_categories','央视/卫视导出分组','categories',None,'节目与导出'),('cc_filename','央视/卫视导出文件名','file',None,'节目与导出'),
 ('local_categories','地方频道导出分组','categories',None,'节目与导出'),('local_filename','地方导出文件名','file',None,'节目与导出'),
 ('overseas_categories','港澳台/海外导出分组','categories',None,'节目与导出'),('overseas_filename','港澳台/海外导出文件名','file',None,'节目与导出'),
 ('exclude_categories','XML 排除分组','categories',None,'节目与导出'),('include_channels','排除分组中仍保留的频道名（每行一个）','lines',None,'节目与导出'),
 ('git_push_enabled','启用 Git 仓库推送','bool',None,'Git 仓库推送'),
 ('git_push_auto','节目单生成后自动推送','bool',None,'Git 仓库推送'),
 ('git_push_provider','仓库平台','git_provider',None,'Git 仓库推送'),
 ('git_push_owner','仓库所有者 / 命名空间','text',100,'Git 仓库推送'),
 ('git_push_repo','仓库名称','text',100,'Git 仓库推送'),
 ('git_push_branch','目标分支','text',100,'Git 仓库推送'),
 ('git_push_token','访问 Token','secret',500,'Git 仓库推送'),
 ('git_push_path','仓库目录（留空为根目录）','text',200,'Git 仓库推送'),
 ('git_push_files','推送文件','git_files',None,'Git 仓库推送'),
 ('git_push_message','提交说明模板','text',200,'Git 仓库推送'),
 ('git_push_author_name','提交作者名称（可选）','text',100,'Git 仓库推送'),
 ('git_push_author_email','提交作者邮箱（可选）','email',200,'Git 仓库推送'),
 ('git_push_timeout_seconds','API 请求超时（秒）',5,300,'Git 仓库推送'),
 ('preview_timeout','单次节目预览超时（秒）',5,90,'节目预览'),('preview_cache_seconds','成功预览缓存（秒，0 不缓存）',0,3600,'节目预览'),
 ('preview_past_days','节目对比可选过去天数',0,31,'节目预览'),('preview_future_days','节目对比可选未来天数',0,31,'节目预览'),
 ('preview_error_cache_seconds','失败预览缓存（秒，0 不缓存）',0,300,'节目预览'),('preview_concurrency','服务端最多同时预览数',1,3,'节目预览'),
 ('preview_rows','每个来源最多显示节目数',10,5000,'节目预览'),('preview_previous_day','分割模式预览时补查前一天衔接节目','bool',None,'节目预览'),
 ('xmltv_download_mib','XMLTV 下载上限（MiB）',1,1024,'XMLTV 来源抓取'),('xmltv_expanded_mib','XMLTV 展开上限（MiB）',1,4096,'XMLTV 来源抓取'),
 ('xmltv_max_programmes','XMLTV 节目条数上限',100,10000000,'XMLTV 来源抓取'),('xmltv_download_seconds','XMLTV 文件下载总时限（秒）',5,3600,'XMLTV 来源抓取'),
 ('xmltv_connect_seconds','XMLTV 连接超时（秒）',1,120,'XMLTV 来源抓取'),('xmltv_read_seconds','XMLTV 读取超时（秒）',1,300,'XMLTV 来源抓取'),
 ('xmltv_retain_days','XMLTV 节目数据保留天数',1,365,'XMLTV 来源抓取'),
 ('xmltv_snapshot_keep','每个来源保留的原始成功快照数（回滚用）',1,10,'XMLTV 来源抓取'),('xmltv_snapshot_grace_seconds','旧快照清理等待（秒）',60,86400,'XMLTV 来源抓取'),
 ('site_name','网站名称','text',80,'网页与后台'),('admin_name','后台名称','text',80,'网页与后台'),
 ('public_base_url','站点公开地址（可留空）','url',2000,'站点侧栏与接口'),
 ('diyp_default_channel','DIYP 默认频道','channel',100,'站点侧栏与接口'),
 ('public_page_size','首页每页频道数（0 显示全部）',0,500,'网页与后台'),
 ('public_show_logos','首页显示频道台标','bool',None,'网页与后台'),
 ('public_list_logo_width','首页列表台标宽度（像素）',24,120,'网页与后台'),
 ('public_detail_logo_width','频道详情台标宽度（像素）',40,180,'网页与后台'),
 ('public_sibling_logo_width','同组列表台标宽度（像素）',20,80,'网页与后台'),
 ('public_show_empty_categories','首页显示没有频道的分类','bool',None,'网页与后台'),
 ('public_show_source','向访客显示节目来源','bool',None,'网页与后台'),
 ('public_show_completion_notes','前台显示节目补全说明','bool',None,'前台文字与公告'),
 ('public_show_notice','显示前台公告栏','bool',None,'前台文字与公告'),
 ('public_notice_title','公告标题','text',100,'前台文字与公告'),
 ('public_notice_text','公告内容','paragraph',4000,'前台文字与公告'),
 ('public_show_footer','显示前台页脚','bool',None,'前台文字与公告'),
 ('public_footer_text','页脚说明','paragraph',2000,'前台文字与公告'),
 ('public_show_admin_link','前台显示后台管理入口','bool',None,'前台文字与公告'),
 ('public_admin_link_label','后台入口文字','text',50,'前台文字与公告'),
 ('public_search_placeholder','频道搜索框提示','text',200,'前台文字与公告'),
 ('public_search_button','频道搜索按钮文字','text',50,'前台文字与公告'),
 ('public_empty_text','频道列表为空时的说明','paragraph',1000,'前台文字与公告'),
 ('public_detail_note','频道详情页说明','paragraph',2000,'前台文字与公告'),
 ('public_show_downloads','显示节目单下载卡片','bool',None,'站点侧栏与接口'),
 ('public_download_title','下载卡片标题','text',100,'站点侧栏与接口'),
 ('public_xml_label','XML 下载名称','text',100,'站点侧栏与接口'),
 ('public_gzip_label','XML.GZ 下载名称','text',100,'站点侧栏与接口'),
 ('public_download_note','下载卡片说明','paragraph',1000,'站点侧栏与接口'),
 ('public_show_help','显示接口与使用说明','bool',None,'站点侧栏与接口'),
 ('public_help_title','接口说明标题','text',100,'站点侧栏与接口'),
 ('public_help_open','默认展开接口说明','bool',None,'站点侧栏与接口'),
 ('public_help_text','接口使用说明文案','paragraph',2000,'站点侧栏与接口'),
 ('public_show_stats','显示数据概况卡片','bool',None,'站点侧栏与接口'),
 ('public_stats_title','数据概况标题','text',100,'站点侧栏与接口'),
 ('public_show_channel_count','显示频道总数','bool',None,'站点侧栏与接口'),
 ('public_channel_label','频道总数名称','text',100,'站点侧栏与接口'),
 ('public_show_enabled_count','显示已启用频道数','bool',None,'站点侧栏与接口'),
 ('public_enabled_label','已启用频道数名称','text',100,'站点侧栏与接口'),
 ('public_show_programme_count','显示节目记录数','bool',None,'站点侧栏与接口'),
 ('public_programme_label','节目记录数名称','text',100,'站点侧栏与接口'),
 ('public_stats_note','数据概况说明文案','paragraph',1000,'站点侧栏与接口'),
 ('catalog_search_limit','每次目录搜索返回条数',10,200,'网页与后台'),
 ('task_log_bytes','任务页面读取日志末尾字节数',1000,200000,'网页与后台'),
 ('task_poll_seconds','任务进度刷新间隔（秒）',1,60,'网页与后台'),
]


class CategoryPicker(forms.CheckboxSelectMultiple):
    template_name='web/widgets/category_picker.html'

    def __init__(self,attrs=None,choices=(),group_label='分组'):
        self.group_label=group_label
        super().__init__(attrs,choices)

    def get_context(self,name,value,attrs):
        context=super().get_context(name,value,attrs)
        context['group_label']=self.group_label
        return context


class DefaultChannelInput(forms.TextInput):
    template_name='web/widgets/default_channel_input.html'

    def get_context(self,name,value,attrs):
        context=super().get_context(name,value,attrs)
        list_id=context['widget']['attrs'].get('id',name)+'-channels'
        context['widget']['attrs']['list']=list_id
        context['channel_list_id']=list_id
        context['channel_choices']=[{'value':identity or tvg_name,'label':label,'tvg_name':tvg_name}
            for identity,tvg_name,label in Channel.objects.order_by('name','pk').values_list('tvg_id','tvg_name','name')]
        return context


class VisibleCategoryPicker(CategoryPicker):
    template_name = 'web/widgets/visible_categories.html'


class SettingsForm(RuntimeConfigForm):
    class Meta(RuntimeConfigForm.Meta):
        fields=RuntimeConfigForm.Meta.fields+('split_midnight','fill_programme_gaps')

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.opts=options(self.instance)
        self.has_webhook = bool(self.opts['notification_webhook_url'])
        self.has_git_token = bool(self.opts['git_push_token'])
        from .channel_categories import all_names
        groups=set(all_names())
        navigation_groups=set(groups)
        from .categories import ordered_names
        from .ordering import GROUPS
        public_groups = navigation_groups | set(GROUPS) | set(self.opts['public_visible_categories'] or ())
        public_choices = [(name, name) for name in ordered_names(public_groups - {''}, self.opts['category_navigation_order'])]
        public_choices.append(('', '未分组频道'))
        for key,_,kind,_,_ in SPECS:
            if kind=='categories': groups.update(self.opts[key])
        for key,label,kind,maximum,_ in SPECS:
            if kind=='bool': field=forms.BooleanField(label=label,required=False)
            elif kind=='prefix': field=forms.CharField(label=label,required=False,max_length=maximum,strip=True,
                widget=forms.TextInput(attrs={'autocomplete':'off','spellcheck':'false','placeholder':'仅填写路径名称'}))
            elif kind=='time': field=forms.TimeField(label=label,required=False,input_formats=['%H:%M'],widget=forms.TimeInput(format='%H:%M',attrs={'type':'time','step':60}))
            elif kind=='display_name': field=forms.ChoiceField(label=label,required=False,choices=[('tvg_name','匹配用的 tvg-name'),('name','频道显示名称')])
            elif kind=='channel': field=forms.CharField(label=label,required=False,max_length=maximum,widget=DefaultChannelInput())
            elif kind=='url': field=forms.URLField(label=label,required=False,max_length=maximum,assume_scheme='https')
            elif kind=='sources':
                from crawl.source_registry import get_source_names
                names={key:value for key,value in get_source_names().items() if key!='xmltv'}
                for source in self.opts[key]: names.setdefault(source,source+'（未加载）')
                field=forms.MultipleChoiceField(label=label,choices=list(names.items()),required=False,widget=CategoryPicker(group_label='来源'))
            elif kind=='categories': field=forms.MultipleChoiceField(label=label,choices=[(v,v) for v in sorted(groups) if v],required=False,widget=CategoryPicker(group_label=label))
            elif kind=='visible_categories':
                field=forms.MultipleChoiceField(label=label, choices=public_choices, required=False,
                                                widget=VisibleCategoryPicker(group_label=label))
            elif kind=='columns':
                from .public_columns import ColumnField, ColumnWidget
                field=ColumnField(label=label,required=False,widget=ColumnWidget(attrs={'rows':5}))
            elif kind=='webhook':
                field=forms.URLField(label=label,required=False,max_length=maximum,assume_scheme='https',
                    widget=forms.PasswordInput(attrs={
                        'autocomplete': 'new-password',
                        'placeholder': '已配置，留空保留原地址' if self.has_webhook else '输入 Webhook 地址',
                    }))
            elif kind=='git_provider':
                field=forms.ChoiceField(label=label,required=False,
                    choices=[('github','GitHub'),('gitee','Gitee')])
            elif kind=='git_files':
                from .git_push import push_file_choices
                field=forms.MultipleChoiceField(label=label,required=False,
                    choices=push_file_choices(self.opts),
                    widget=CategoryPicker(group_label='推送文件'))
            elif kind=='secret':
                field=forms.CharField(label=label,required=False,max_length=maximum,
                    widget=forms.PasswordInput(attrs={
                        'autocomplete': 'new-password',
                        'placeholder': '已配置，留空保留原 Token' if self.has_git_token else '输入 GitHub/Gitee 访问 Token',
                    }))
            elif kind=='email':
                field=forms.EmailField(label=label,required=False,max_length=maximum)
            elif kind=='ordered_categories':
                from .category_order import CategoryOrderField, CategoryOrderWidget
                from .ordering import GROUPS
                field=CategoryOrderField(label=label,required=False,max_length=maximum,
                    widget=CategoryOrderWidget(navigation_groups | set(GROUPS)))
            elif kind in ('text','file','lines','paragraph'):
                field=forms.CharField(label=label,required=False,max_length=maximum or 10000,
                    widget=forms.Textarea(attrs={'rows':3}) if kind in ('lines','paragraph') else forms.TextInput())
            else: field=forms.IntegerField(label=label,required=False,min_value=kind,max_value=maximum)
            field.initial='\n'.join(self.opts[key]) if kind=='lines' else self.opts[key]
            if kind=='secret':
                field.initial=''
            if kind == 'visible_categories' and field.initial is None:
                field.initial = [value for value, _ in public_choices]
            self.fields[key]=field
        self.fields['public_visible_categories'].help_text = '默认全部显示。可搜索并勾选访客可见的分组，全部取消则访客不显示任何频道；全选恢复默认，并自动开放以后新增的分组。选择部分后，新分组默认隐藏。多分组频道匹配任一已选分组即可显示，隐藏标签不展示。当前已登录的有效后台管理员不受限制。仅影响网页，不改变 DIYP 或 XMLTV 导出。'
        self.fields['epg_prefix'].help_text='DIYP 与 XML 下载的统一路径前缀，默认 epg，即 /epg/。只填写路径名称；保存后立即切换，旧路径不再保留。'
        self.fields['web_prefix'].help_text='前台频道目录和详情页的路径前缀，默认 web，即 /web/。只填写路径名称；根路径保持空白。'
        self.fields['admin_prefix'].help_text='管理后台的路径前缀，默认 admin，即 /admin/。只填写路径名称；修改后请使用新地址重新登录或继续访问。'
        for key in ('public_columns_desktop','public_columns_mobile'):
            self.fields[key].help_text='勾选显示列并用上移／下移调整顺序；频道名称必须保留。手机端适用于宽度不超过 767 像素的页面。只影响前台表格。'
        self.fields['notification_webhook_url'].help_text='通过 HTTP POST 发送 JSON。开启通知时需配置地址，输入新地址后保存即可替换。'
        self.fields['notification_missing_count'].help_text='达到数量或占比任一阈值即通知。填 0 关闭数量判断。'
        self.fields['notification_missing_percent'].help_text='按已启用且需要抓取节目单的频道计算。填 0 关闭占比判断。'
        self.fields['notification_source_failures'].help_text='按来源实际请求连续失败数判断，成功即清零；不因打开健康页重复计数。'
        self.fields['notification_sparse_programme_max'].help_text='默认 1。启用频道当天有真实节目但不超过此值时，会列入“节目条数异常”并触发通知；填 0 关闭此项通知，页面仍保留异常提示。用于发现来源只返回当前节目或单条兜底。'
        self.fields['notification_missing_after'].help_text='北京时间；每日此时间后检查已启用且配置有节目表的频道。无节目数量／比例达到阈值，或存在节目过少频道时告警；没有启用频道时不告警。'
        self.fields['git_push_enabled'].help_text='启用后可使用“立即推送”，并允许下方自动推送开关生效；未启用时不会向任何仓库发送文件。'
        self.fields['git_push_auto'].help_text='开启后，节目单抓取、XML 重新生成或补抓成功生成 XML 后自动排队推送；同一时间只保留一个推送任务。'
        self.fields['git_push_provider'].help_text='一次只推送到一个仓库；切换平台后需重新填写对应仓库和 Token。'
        self.fields['git_push_owner'].help_text='仓库所有者或组织名称，例如 GitHub 的 zsz520；不要填写完整仓库 URL。'
        self.fields['git_push_repo'].help_text='仓库名称，例如 epg；与上方所有者共同组成 owner/repo。'
        self.fields['git_push_branch'].help_text='目标分支必须已经存在。GitHub 常见为 main，Gitee 常见为 master，请按仓库实际填写。'
        self.fields['git_push_token'].help_text='只写入不显示；留空保留已保存的 Token，勾选清除可删除。GitHub 需要 Contents 写入权限，Gitee 需要仓库写入权限。Token 不进入任务日志或修改记录。'
        self.fields['git_push_path'].help_text='可留空推送到仓库根目录；填写 epg 表示写入仓库的 epg/ 目录。不要填绝对路径或 ..。'
        self.fields['git_push_files'].help_text='选择要推送的已生成文件；XML 文件名跟随上方导出设置。未生成的文件会使推送任务失败。'
        self.fields['git_push_message'].help_text='支持 {date}、{time}、{site} 占位符，分别替换为北京时间日期、时间和站点名称；不能换行。'
        self.fields['git_push_author_name'].help_text='可留空使用访问令牌对应账号；填写时名称和邮箱需同时填写。'
        self.fields['git_push_author_email'].help_text='可留空使用访问令牌对应账号；不会显示在任务日志中。'
        self.fields['git_push_timeout_seconds'].help_text='仅限制单次 GitHub／Gitee API 请求；批量文件仍受任务超时限制。'
        self.fields['recrawl_days'].help_text='配合“每轮重抓”或原重新抓取模式使用；不超过抓取天数。'
        self.fields['auto_disable_empty_channels'].help_text='默认关闭。开启后积累正常抓取的当天空节目证据；连续 5 个已结束自然日均确认无节目，且当天及未来也没有已存节目时，自动设为否。网络、认证、配置错误和未来日期不累计；手动重新开启后从零积累，后台任务保留记录。'
        self.fields['auto_disable_failed_channels'].help_text='默认关闭，与“连续 5 天无节目”规则相互独立。开启后按北京时间自然日记录普通节目抓取和失败补抓：同一轮任务中某频道所有目标日期均失败记 1 次失败，任一日成功则清零当天连续失败次数。连续达到设定天数且每天至少达到设定次数时，自动将“是否有节目表”设为否；手动重新启用、修改来源映射或开启本开关会清空证据。预览、单频道测试和指定日期覆盖重抓不计入。'
        self.fields['auto_disable_failure_days'].help_text='默认 3 天；必须连续自然日，缺一天即重新计数。'
        self.fields['auto_disable_failure_count'].help_text='默认 3 次；按频道每轮完整抓取结果计数，同一轮多个日期都失败只算一次。'
        for prefix in ('diyp',):
            self.fields[prefix+'_rate_limit_enabled'].help_text='按直接连接 IP 计数，同一接口跨进程共享；超过限制返回 429 和 Retry-After。反向代理后的用户可能共享同一 IP，不信任客户端转发头。'
            self.fields[prefix+'_key_required'].help_text='在侧栏“接口访问密钥”创建并启用允许 DIYP 的密钥。支持 X-API-Key、Authorization: Bearer 或 key 参数；停用或重置密钥立即失效。'
        self.fields['debug_api_enabled'].help_text='只读诊断接口。必须使用勾选“允许 AI 调试 API”的访问密钥，并通过 X-API-Key 或 Authorization: Bearer 请求；不接受 URL 参数密钥。不返回代理、Token、环境变量值、Webhook 地址或原始日志。'
        self.fields['debug_rate_limit_per_minute'].help_text='按访问密钥与直接连接 IP 共同计数；超过限制返回 429 和 Retry-After。'
        self.fields['public_coverage_gap_minutes'].help_text='筛选“全天覆盖不完整”时使用；按已保存的真实节目区间检查，不使用“精彩继续”补全掩盖缺口。'
        self.fields['daily_first_full_refresh'].help_text='默认关闭。开启后，每天首轮整批抓取刷新所有启用频道在抓取天数范围内的已有节目；仅该轮独立覆盖总重抓开关和频道当天重抓开关。停用频道不抓取。轮次完成后当天不再全量触发，重启不重置；手动选中频道和预览不计入首轮。'
        self.fields['daily_first_full_refresh'].help_text+=f' 最近完成日期：{self.instance.last_daily_full_refresh or "尚未执行"}。'
        self.fields['enable_recrawl'].help_text='常规抓取必须与频道自己的开关同时开启；总开关不会覆盖关闭的频道。关闭时常规整批任务只补缺失日期。每日首次全量重抓是独立开关；手动“抓取选中频道”仍可执行。'
        self.fields['refresh_existing'].help_text='仅总开关和频道自己的开关都开启时，扩展到前 N 天已有节目。'
        self.fields['traditional_to_simplified'].help_text='作用于网页、预览和导出；新抓取保留原文。历史上已转换入库的文字需重新抓取才能恢复繁体。不会改动频道名称、tvg-id 或来源 ID。'
        self.fields['retries'].help_text='包含首轮；批量抓取、覆盖重抓和失败补抓会先完成同一来源的一整轮，再统一重试失败项，最多执行此次数。单频道预览仍按每个来源使用此次数。'
        self.fields['retry_delay_seconds'].help_text='同一来源相邻两轮统一重试之间等待；默认 1 秒，0 表示立即重试。'
        self.fields['retain_days'].help_text='默认不清理；只有启用上方自动清理开关才删除过期节目。'
        self.fields['xmltv_download_seconds'].help_text='仅限制下载阶段；单个 XMLTV 来源的下载、解压与索引整体受下方单文件超时限制。'
        self.fields['xmltv_retain_days'].help_text='默认 7 天，含当天。每次 XMLTV 更新后，过去日期在保留窗口内按日期合并，今天和未来日期由最新文件整体覆盖，并删除窗口之前的日期；DIYP 的 XMLTV 兜底查询会读取这些日期。原始 XML 快照仍按“成功快照数”滚动保留，避免重复占用磁盘。'
        self.fields['xmltv_snapshot_keep'].help_text='仅用于回滚最近成功的原始 XMLTV 文件及索引，不代表节目可查询天数。'
        self.fields['catalog_bootstrap_new_sources'].help_text='默认开启。重启后发现 data/sources 中没有目录的新来源，自动排队抓取；独立于定时总开关和来源范围，不会自动新增实际频道。'
        self.fields['catalog_retry_failed_on_restart'].help_text='配合新来源首次抓取；开启后，首次抓取失败的来源下次重启再尝试，已有目录的来源不重复抓取。'
        self.fields['catalog_refresh_on_restart'].help_text='需要开启自动抓取频道列表。每次重启刷新选定范围；已有目录抓取任务排队或执行时，不重复提交整批任务。'
        self.fields['catalog_sources'].help_text='定时与每次重启刷新使用此范围；不选表示所有脚本来源。新来源首次抓取、手动指定来源不受此范围限制；XMLTV 文件由独立更新任务和计划维护。'
        self.fields['source_concurrency'].help_text='1–8，默认 3。限制节目单和脚本频道目录任务同时运行的主来源数量；每个来源内部的频道/日期并发数在“环境变量”中单独设置。设为 1 时来源之间依次执行，来源内部仍可并发。保存后下一次任务生效；XMLTV 文件下载使用独立任务。'
        self.fields['catalog_retries'].help_text='含首次尝试；空目录、超时或执行失败时按此次数重试，失败保留原目录。'
        self.fields['source_timeout_seconds'].help_text='仅限制单个脚本来源每次目录抓取；XMLTV 使用独立超时。'
        self.fields['xmltv_source_timeout_seconds'].help_text='含下载、解压和索引；与脚本来源目录超时分开。失败保留最近成功快照。'
        self.fields['public_base_url'].help_text='留空按当前访问的协议、域名和端口显示完整地址。反向代理需固定外网地址时填写 http(s)://域名:端口，不含路径。'
        self.fields['public_show_notice'].help_text='开启且公告内容非空时，在首页和频道详情页顶部显示。'
        for key in ('public_notice_text','public_footer_text','public_empty_text','public_detail_note'):
            self.fields[key].help_text='支持多行纯文字，自动换行；HTML 按文字显示。留空不显示此说明。'
        self.fields['public_show_admin_link'].help_text='仅控制前台是否显示后台入口；直接访问当前管理后台路径不受影响。'
        self.fields['public_admin_link_label'].help_text='留空使用“后台管理”。'
        self.fields['public_search_button'].help_text='留空使用“搜索频道”。'
        self.fields['diyp_default_channel'].help_text='可选择已有频道，或填写 tvg-name / tvg-id；缺少 ch 时使用，默认 CCTV1。缺少 date 时使用北京时间当天，不会触发远程抓取。'
        self.fields['diyp_enabled'].help_text='关闭后 DIYP 节目单与独立台标查询对所有访问者返回 403，隐藏首页接口地址；保存立即生效，不影响 XML 下载或后台抓取。'
        self.fields['access_log_enabled'].help_text='默认开启。记录路径、状态码、响应耗时、直接连接 IP 和登录身份，并按日聚合公开 DIYP / 台标请求的频道 ID、查询日期、命中结果与耗时；不记录原始 ch、频道名、查询参数、POST 内容或 Cookie。静态文件、台标、健康探测和日志查看页不记录。'
        self.fields['access_log_retention_days'].help_text='定期清理过期的访问日志和公开接口聚合统计；不影响抓取日志。'
        self.fields['access_log_max_rows'].help_text='定期清理超过条数上限的旧记录；高流量时可关闭日志记录。'
        self.fields['diyp_pretty_json'].help_text='默认缩进显示并直接输出中文，保持 application/json 和原节目字段；关闭后使用紧凑 JSON。'
        self.fields['diyp_info_url'].help_text='仅控制 DIYP 返回的 url 信息字段；不是节目来源接口，也不会向此地址发起请求。'
        self.fields['diyp_regex_enabled'].help_text='默认开启。精确名称 / ID 优先；未命中时，以原始 ch 查询各启用频道的“本频道正则”（忽略大小写）。多频道同时命中时返回冲突，不任意选台；未命中再走原名称清理。'
        self.fields['diyp_fuzzy_enabled'].help_text='默认开启。精确匹配、频道正则和清理后精确匹配均未命中时，节目单按“数据库频道名以查询名开头（较短优先）→查询名包含数据库频道名（较长优先）”匹配；台标映射、台标库和 XMLTV 台标目录按双向包含匹配。关闭后只接受精确、正则及清理后的精确名称。'
        self.fields['diyp_xmltv_fallback'].help_text='默认开启。本地频道没有可用节目时，按来源创建顺序查询启用了“用于 DIYP 兜底”的 XMLTV 保留库与当前快照。关闭后 DIYP 只读取本地频道节目。'
        self.fields['diyp_default_logo_enabled'].help_text='默认关闭。开启后，DIYP 与独立台标查询在映射、频道台标、XMLTV 台标和模糊匹配都没有结果时返回台标管理中配置的默认台标；留空仍不返回。'
        self.fields['diyp_normalize_enabled'].help_text='只用于 DIYP 在精确匹配和频道正则均未命中后的查找；不修改数据库名称、来源 ID、前台搜索、频道详情或 XML。关闭后，下方名称清理规则不执行。'
        self.fields['diyp_normalize_remove_terms'].help_text='按普通文字匹配，忽略大小写，较长词优先；不是正则。例如每行填写“高清”“HD”“频道”。清空表示不移除任何词。'
        self.fields['diyp_normalize_replacements'].help_text='普通文字按行顺序替换，忽略大小写，例如 BTV=>北京、央视综合=>CCTV1。右侧留空表示删除；反斜杠按普通文字处理。清空表示不替换。'
        self.fields['diyp_normalize_format_tags'].help_text='清理 [...]、1080P、720、8M、50FPS 等旧版格式标记；需要保留这些文字时关闭。'
        self.fields['diyp_normalize_cctv'].help_text='沿用旧逻辑：CCTV01 去前导零，部分 CCTV 名称去附加 4K 或非数字前缀；CCTV4K、CCTV5+ 保留。'
        self.fields['public_show_channel_count'].help_text='后台已配置的频道总数，包含停用频道；不随前台分类或搜索变化。'
        self.fields['public_page_size'].help_text='默认每页 100 个，减少大量频道时的页面加载；分页保留分类、搜索和后台排序。0 表示不分页。'
        self.fields['public_show_logos'].help_text='关闭后首页不加载外部台标图片，适合网络较慢时使用；不影响频道配置和 XML 导出。'
        for key in ('public_list_logo_width','public_detail_logo_width','public_sibling_logo_width'):
            self.fields[key].help_text='图片等比缩放、完整显示；保存后前台刷新生效，手机端自动限制尺寸。留空保留当前值。'
        self.fields['public_show_empty_categories'].help_text='仅影响前台分类导航，不隐藏后台分组，也不改变频道顺序。'
        self.fields['public_show_source'].help_text='默认关闭，访客和普通前台账号看不到节目来源；当前已登录后台的有效管理员账号仍可查看。退出登录后按访客设置显示。开启后访客也可查看；不改变 DIYP 或 XML 导出。'
        self.fields['public_show_completion_notes'].help_text='默认关闭，访客看不到缺失补全、时间补全、跨日衔接及具体原因；当前已登录后台的有效管理员账号仍可查看。开启后访客也可查看；关闭后不影响 DIYP、XMLTV 或后台节目数据。'
        self.fields['category_navigation_order'].help_text='拖动或使用上移／下移按钮排序，保存后前台和后台分组导航共用此顺序。“全部”固定在最前；未列出的新分组按默认顺序追加。恢复默认或清空按行编辑内容可取消自定义。不改变频道行顺序或 XML 导出顺序。'
        self.fields['export_display_name'].help_text='只改变 XML 的 display-name，tvg-id 和播放器匹配 ID 保持不变。'
        self.fields['export_include_logos'].help_text='默认关闭；开启后导出频道配置中的 HTTP/HTTPS 台标地址。'
        self.fields['export_include_descriptions'].help_text='默认开启；关闭后 XML 中的 programme 不输出 desc，节目标题和其他字段保留。'
        self.fields['export_generator_info_url'].help_text='默认留空，此时 XML 的 tv 不输出 generator-info-url；填写 HTTP/HTTPS 地址后才会写入。'
        self.fields['export_include_placeholder'].help_text='默认开启，保留 ID 为 9999 的兼容占位频道；与缺失时段“精彩继续”补全开关独立。'
        self.fields['preview_past_days'].help_text='默认 7 天；0 表示不能选择过去日期。来源是否提供历史节目由接口决定，预览不会写入数据库。'
        self.fields['preview_future_days'].help_text='默认 7 天；0 表示不能选择未来日期。增加天数不会触发自动抓取，也不保证来源提供对应日期。'
        self.fields['failure_retry_batch_size'].help_text='默认 50 个频道/日期；仅控制自动补抓每批大小，不改变来源顺序或每个来源的重试次数。'
        self.fields['backup_time'].help_text='24 小时制，可精确到分钟；需要开启每天自动完整备份。原整点备份时间自动沿用。'
        self.fields['cleanup_time'].help_text='留空沿用每隔 24 小时清理；填写后按北京时间每日定时，需要开启自动清理。'
        self.fields['task_poll_seconds'].help_text='默认 2 秒；仅控制任务详情页面刷新频率，不改变后台调度和抓取频率。切换到其他标签页时暂停刷新。'
        self.fields['public_show_enabled_count'].help_text='当前前台已启用、可展示的频道数，不随分类或搜索变化。'
        self.fields['all_filename'].help_text='默认 all.xml；同时生成同名 .gz 文件。保存后自动提交 XML 生成任务，首页下载地址随之更新。'
        self.fields['split_midnight'].help_text='默认开启；所有来源统一处理，只有前一天节目实际结束时间超过午夜时才拆分并沿用名称。原始数据保留。'
        self.fields['fill_programme_gaps'].help_text='默认开启；控制其他时段空档是否使用补全节目名。关闭后不生成其他空档占位。'
        self.fields['gap_filler_title'].help_text='默认“精彩继续”；只用于其他时段空档，凌晨开头缺失段使用单独的设置。'
        self.fields['fill_midnight_start'].help_text='默认开启；只在当天开头缺少第一条节目且无法由前一天跨午夜节目衔接时，用凌晨补全节目名补齐。'
        self.fields['midnight_start_title'].help_text='默认“开始”；用于当天开头无法跨午夜衔接的缺失段。'
        self.fields['code_update_github_accelerators'].help_text='每行一个 HTTPS 加速前缀（例如 https://ghfast.top/）或含 {url} 的地址模板。主机须先加入 EPG_CODE_UPDATE_ACCELERATOR_HOSTS；后台代码升级先直连 GitHub，失败后按顺序尝试。'
        self.fields['tvmao_fetch_descriptions'].help_text='默认关闭；开启后为电视猫节目补查详情页简介，单频道最多 40 个详情页并使用 24 小时缓存。'
        self.fields['auto_retry_failures'].help_text='只自动补抓今天且当天重新确认的失败项；不处理未来日期或前一天留下的占位失败。定时、滚动和手动抓取优先，自动补抓会主动让路。'
        self.fields['failure_retry_rounds'].help_text='补抓轮数不含原始整批抓取；每批结束后重新开始失败等待时间，每轮内部先完成同来源整轮抓取，再统一重试失败项，成功后自动清除失败状态。'
        self.fields['quality_check'].help_text='默认关闭。检查有足够旧节目的日期，数量骤减或空缺过长时保留旧节目并记录失败项。判断在入库前执行，原始节目参与比较。'
        self.fields['auto_backup'].help_text='包含数据库、账号、设置、自定义来源、XMLTV 快照和导出文件。通过后台串行任务执行；保存后按下一个时间点执行。'
        self.fields['auto_cleanup'].help_text='默认关闭。每日清理已完成任务的旧日志、过期预览缓存和超出保留份数的备份；不删频道、节目、自定义来源、XMLTV 快照。可先到维护中心预览。'
        advanced={'catalog_retry_delay_seconds','retry_delay_seconds','quality_min_percent','quality_min_old_count','quality_gap_minutes','backup_hour','backup_keep','cleanup_log_days','cleanup_cache_days','xmltv_download_mib','xmltv_expanded_mib','xmltv_max_programmes','xmltv_download_seconds','xmltv_connect_seconds','xmltv_read_seconds','xmltv_retain_days','xmltv_snapshot_keep','xmltv_snapshot_grace_seconds','task_log_bytes','preview_error_cache_seconds','preview_rows','preview_concurrency'}
        for key,field in self.fields.items():
            field.is_advanced = key in advanced
            field.is_toggle = isinstance(field, forms.BooleanField)

    def clean_diyp_info_url(self):
        from urllib.parse import urlsplit
        value=self.cleaned_data.get('diyp_info_url','')
        if value:
            parts=urlsplit(value)
            if parts.scheme not in ('http','https') or parts.username or parts.password:
                raise forms.ValidationError('请填写不含账号密码的 HTTP/HTTPS 公开信息地址。')
        return value

    def clean_gap_filler_title(self):
        return (self.cleaned_data.get('gap_filler_title') or '').strip() or '精彩继续'

    def clean_midnight_start_title(self):
        return (self.cleaned_data.get('midnight_start_title') or '').strip() or '开始'

    def clean_code_update_github_accelerators(self):
        from .code_update import normalize_accelerators
        raw = self.cleaned_data.get('code_update_github_accelerators') or []
        if isinstance(raw, str):
            raw = raw.splitlines()
        existing = list(self.opts.get('code_update_github_accelerators') or [])
        incoming = [str(item).strip() for item in raw if str(item).strip()]
        if incoming == existing:
            return existing
        try:
            return normalize_accelerators(raw)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from None

    def clean(self):
        data=super().clean()
        full=self.data.get('_settings_full')=='1'
        modern=self.data.get('_settings_version') in ('2','3','4','5','6','7','8')
        public_modern=self.data.get('_settings_version') in ('3','4','5','6','7','8')
        if not full and 'split_midnight' not in self.data:
            data['split_midnight']=self.instance.split_midnight
        if not full and 'fill_programme_gaps' not in self.data:
            data['fill_programme_gaps']=self.instance.fill_programme_gaps
        for key,_,kind,_,_ in SPECS:
            new_option=key.startswith('catalog_')
            preserve_new=(new_option and not modern) or (key.startswith('public_') and not public_modern) or (key in CUSTOM_OPTIONS and self.data.get('_settings_version') not in ('4','5','6','7','8')) or (key=='diyp_enabled' and self.data.get('_settings_version') not in ('5','6','7','8')) or (key=='diyp_regex_enabled' and self.data.get('_settings_version') not in ('6','7','8')) or (key=='diyp_fuzzy_enabled' and self.data.get('_diyp_fuzzy_version')!='1') or (key=='diyp_xmltv_fallback' and self.data.get('_diyp_fallback_version')!='1') or (key=='xmltv_retain_days' and self.data.get('_xmltv_retention_version')!='1') or (key.startswith('diyp_normalize_') and self.data.get('_settings_version') not in ('7','8')) or (key in ('access_log_enabled','diyp_pretty_json','diyp_info_url') and self.data.get('_settings_version')!='8')
            preserve_new = preserve_new or (key in ACCESS_OPTIONS and key not in self.data and self.data.get('_access_settings_version') != '1')
            preserve_new = preserve_new or (key in PUBLIC_CONTENT_OPTIONS and self.data.get('_public_content_version') != '1')
            preserve_new = preserve_new or (key == 'public_show_source' and self.data.get('_public_source_version') != '1')
            preserve_new = preserve_new or (key == 'public_show_completion_notes'
                                            and self.data.get('_public_completion_version') != '1')
            preserve_new = preserve_new or (key == 'public_visible_categories' and self.data.get('_public_categories_version') != '1')
            preserve_new = preserve_new or (key in ('gap_filler_title','fill_midnight_start','midnight_start_title')
                                            and self.data.get('_gap_settings_version') != '1')
            preserve_new = preserve_new or (key == 'code_update_github_accelerators'
                                            and self.data.get('_code_update_version') != '1')
            preserve_new = preserve_new or (key == 'tvmao_fetch_descriptions'
                                            and self.data.get('_tvmao_description_version') != '1')
            preserve_new = preserve_new or (key == 'export_include_descriptions'
                                            and self.data.get('_export_description_version') != '1')
            preserve_new = preserve_new or (key == 'export_generator_info_url'
                                            and self.data.get('_export_generator_info_version') != '1')
            preserve_new = preserve_new or (key in ('auto_disable_failed_channels','auto_disable_failure_days','auto_disable_failure_count')
                                            and self.data.get('_auto_disable_failure_version') != '1')
            preserve_new = preserve_new or (key.startswith('notification_') and self.data.get('_notification_version') != '1')
            preserve_new = preserve_new or (key.startswith('git_push_') and self.data.get('_git_push_version') != '1')
            if key not in self.data and (not full or kind not in ('bool','categories','lines','sources','visible_categories','git_files') or preserve_new):
                data[key]=self.opts[key]
            if kind == 'visible_categories' and key in self.data and data.get(key) is not None and key not in self.errors:
                selected = data[key]
                if set(selected) == {value for value, _ in self.fields[key].choices}:
                    data[key] = None
            if kind == 'columns' and key in self.data and not data.get(key) and key not in self.errors:
                self.add_error(key,'请至少保留“频道名称”（name）列。')
            if isinstance(kind,int) and data.get(key) is None:
                data[key]=self.opts[key]
            if kind=='lines' and isinstance(data.get(key),str):
                data[key]=[line.strip() for line in data[key].splitlines() if line.strip()]
            if kind=='git_files' and data.get(key) is None:
                data[key]=[]
            if kind=='time' and key in data:
                value=data[key]
                data[key]=value.strftime('%H:%M') if hasattr(value,'strftime') else (value or '')
        if 'backup_time' not in self.data and 'backup_hour' in self.data:
            try:
                hour=int(self.data['backup_hour'])
                if not 0<=hour<=23: raise ValueError
                data['backup_time']=f'{hour:02d}:00'
            except (ValueError,TypeError):self.add_error('backup_time','备份小时应为 0 至 23。')
        for key in ('site_name','admin_name'):
            if not data.get(key): self.add_error(key,'名称不能为空。')
        from .path_config import validate_prefix
        prefix_values={}
        for key in ('epg_prefix','web_prefix','admin_prefix'):
            value=data.get(key,self.opts.get(key,''))
            try:
                normalized=validate_prefix(value)
            except ValueError as exc:
                self.add_error(key,str(exc))
                continue
            data[key]=normalized
            prefix_values[key]=normalized.casefold()
        if len(set(prefix_values.values())) != len(prefix_values):
            self.add_error(None,'节目接口、前台页面和管理后台的访问路径不能重复。')
        if not data.get('diyp_default_channel'):
            self.add_error('diyp_default_channel','默认频道不能为空。')
        if not data.get('backup_time'):self.add_error('backup_time','请选择每日备份时间。')
        if not data.get('notification_missing_after'):self.add_error('notification_missing_after','请选择无节目检查开始时间。')
        if self.data.get('_clear_webhook') == '1':
            if self.data.get('notification_webhook_url'):
                self.add_error('notification_webhook_url','请在替换地址和清除地址中选择一项。')
            else:
                data['notification_webhook_url'] = ''
        elif 'notification_webhook_url' in data and not data['notification_webhook_url']:
            data['notification_webhook_url'] = self.opts['notification_webhook_url']
        if data.get('notification_enabled') and not data.get('notification_webhook_url') and 'notification_webhook_url' not in self.errors:
            self.add_error('notification_webhook_url','启用异常通知时请填写 Webhook 地址。')
        if data.get('notification_webhook_url'):
            from urllib.parse import urlsplit
            target=urlsplit(data['notification_webhook_url'])
            if target.scheme not in ('http','https') or target.username or target.password or target.fragment:
                self.add_error('notification_webhook_url','请使用不含账号密码或片段的 HTTP/HTTPS 地址。')
        if self.data.get('_clear_git_token') == '1':
            if self.data.get('git_push_token'):
                self.add_error('git_push_token','请在替换 Token 和清除 Token 中选择一项。')
            else:
                data['git_push_token'] = ''
        elif 'git_push_token' in data and not data['git_push_token'] and 'git_push_token' not in self.errors:
            data['git_push_token'] = self.opts['git_push_token']
        if data.get('git_push_token'):
            data['git_push_token'] = str(data['git_push_token']).strip()
        from .git_push import validate_config_values
        for key, message in validate_config_values(data).items():
            self.add_error(key, message)
        if not data.get('export_display_name'):self.add_error('export_display_name','请选择 XML 频道显示名称。')
        if data.get('public_base_url'):
            from .site_context import public_base
            try:
                data['public_base_url']=public_base(data['public_base_url'])
            except ValueError:
                self.add_error('public_base_url','填写 http(s)://域名:端口，不包含账号、路径、查询参数或片段。')
        generator_info_url = data.get('export_generator_info_url')
        if generator_info_url:
            from urllib.parse import urlsplit
            target = urlsplit(generator_info_url)
            if (target.scheme not in ('http', 'https') or not target.hostname
                    or target.username or target.password or target.fragment):
                self.add_error('export_generator_info_url','请填写不含账号密码或片段的 HTTP/HTTPS 地址。')
        if data.get('export_days',1)>data.get('crawl_days',31): self.add_error('export_days','导出天数不能超过抓取天数。')
        if data.get('recrawl_days',1)>data.get('crawl_days',31): self.add_error('recrawl_days','重新抓取天数不能超过抓取天数。')
        if data.get('xmltv_expanded_mib',4096)<data.get('xmltv_download_mib',1): self.add_error('xmltv_expanded_mib','展开上限不能小于下载上限。')
        if data.get('source_timeout_seconds',0)>data.get('catalog_task_timeout_seconds',86400): self.add_error('source_timeout_seconds','单来源目录超时不能超过频道目录整批任务超时。')
        if data.get('xmltv_source_timeout_seconds',0)>data.get('xmltv_task_timeout_seconds',86400): self.add_error('xmltv_source_timeout_seconds','单文件超时不能超过 XMLTV 整批任务超时。')
        import re
        files=[]
        for key in ('all_filename','cc_filename','local_filename','overseas_filename'):
            value=data.get(key,'')
            if not re.fullmatch(r'[A-Za-z0-9_-]+\.xml',value): self.add_error(key,'使用不含路径的英文、数字、下划线或横线文件名，扩展名 .xml。')
            files.append(value.casefold())
        if len(set(files))!=4: self.add_error(None,'导出文件名不能重复（不区分大小写）。')
        from .channel_names import replacement_pairs
        try:
            replacement_pairs(data.get('diyp_normalize_replacements', []))
        except forms.ValidationError as exc:
            self.add_error('diyp_normalize_replacements', exc)
        if len(data.get('diyp_normalize_remove_terms', []))>100:
            self.add_error('diyp_normalize_remove_terms','最多填写 100 个清理词。')
        from .models import ApiAccessKey
        activating = (not self.opts['diyp_key_required'] or
                      (not self.opts['diyp_enabled'] and data.get('diyp_enabled')))
        if (activating and data.get('diyp_enabled') and data.get('diyp_key_required')
                and not ApiAccessKey.objects.filter(enabled=True, allow_diyp=True).exists()):
            self.add_error('diyp_key_required','请先在“接口访问密钥”创建并启用一个允许 DIYP 的密钥。')
        return data

    def save(self,commit=True):
        instance=super().save(commit=False)
        reset_empty = not self.opts['auto_disable_empty_channels'] and self.cleaned_data['auto_disable_empty_channels']
        reset_failed = not self.opts['auto_disable_failed_channels'] and self.cleaned_data['auto_disable_failed_channels']
        instance.options={**(instance.options or {}), **{key:self.cleaned_data[key] for key,*_ in SPECS}}
        instance.options.pop('list_per_page', None)
        for key in REMOVED_OPTIONS:
            instance.options.pop(key, None)
        if commit:
            from django.db import transaction
            with transaction.atomic():
                instance.save()
                if reset_empty:
                    from .models import ChannelEmptyDay
                    ChannelEmptyDay.objects.all().delete()
                if reset_failed:
                    from .models import ChannelFailureDay
                    ChannelFailureDay.objects.all().delete()
        return instance

    def sections(self):
        sections=[('节目单自动抓取', ('auto_crawl','epg_schedule_mode','interval_seconds','epg_interval_unit','epg_schedule_times','crawl_on_start')),
                  ('频道列表自动抓取', ('auto_catalog','catalog_schedule_mode','catalog_interval_seconds','catalog_interval_unit','catalog_schedule_times','catalog_on_start','source_timeout_seconds')),
                  ('XMLTV 来源抓取', ('auto_xmltv','xmltv_schedule_mode','xmltv_interval_seconds','xmltv_interval_unit','xmltv_schedule_times','xmltv_on_start')),
                  ('抓取并发', ()),
                  ('任务超时与统一处理', ('task_timeout_seconds','split_midnight','fill_programme_gaps'))]
        groups = {title: list(fields) for title, fields in sections}
        for key, _, _, _, title in SPECS:
            groups.setdefault(title, []).append(key)
        anchors = {'异常通知': 'notifications', '抓取并发': 'concurrency', '分组导航': 'categories',
                   '前台显示列': 'public-columns', '接口访问控制': 'api-access', 'Git 仓库推送': 'git-push'}
        return [{'title': title, 'id': anchors.get(title, f'settings-section-{index}'),
                 'fields': [self[key] for key in names]}
                for index, (title, names) in enumerate(groups.items(), 1)]
