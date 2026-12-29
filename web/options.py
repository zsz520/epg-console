"""Typed, public runtime knobs. Deployment/security settings remain in Compose."""
DEFAULTS = {
    'epg_prefix':'epg', 'web_prefix':'web', 'admin_prefix':'admin',
    'diyp_rate_limit_enabled':True, 'diyp_rate_limit_per_minute':120, 'diyp_key_required':False,
    'debug_api_enabled':True, 'debug_rate_limit_per_minute':60,
    'public_stale_hours':48, 'public_coverage_gap_minutes':5,
    'auto_disable_empty_channels':False,
    'auto_disable_failed_channels':False, 'auto_disable_failure_days':3, 'auto_disable_failure_count':3,
    'access_log_enabled':True, 'access_log_retention_days':7, 'access_log_max_rows':20000,
    'diyp_pretty_json':True, 'diyp_info_url':'',
    'gap_filler_title':'精彩继续', 'fill_midnight_start':True,
    'midnight_start_title':'开始',
    'diyp_enabled':True, 'diyp_regex_enabled':True,
    'diyp_fuzzy_enabled':True, 'diyp_xmltv_fallback':True,
    'diyp_normalize_enabled':True, 'diyp_normalize_uppercase':True,
    'diyp_normalize_whitespace':True, 'diyp_normalize_format_tags':True,
    'diyp_normalize_cctv':True,
    'diyp_normalize_remove_terms':['超高清','超清','高清','蓝光','频道','标清','FHD','HD','HEVC','HDR','-'],
    'diyp_normalize_replacements':['BTV=>北京','BRTV=>北京','CQTV=>重庆'],
    'public_base_url':'', 'diyp_default_channel':'CCTV1', 'public_page_size':100,
    'diyp_default_logo':'', 'diyp_default_logo_enabled':False,
    'public_show_logos':True, 'public_show_empty_categories':True,
    'public_show_source':False,
    'public_visible_categories':None,
    'public_columns_desktop':['number','logo','name','tvg_name','tvg_id','categories','programmes','latest'],
    'public_columns_mobile':['number','logo','name','tvg_name','tvg_id','categories','programmes','latest'],
    'notification_enabled':False, 'notification_webhook_url':'',
    'notification_source_failures':3, 'notification_missing_count':10, 'notification_missing_percent':30,
    'notification_sparse_programme_max':1,
    'notification_missing_after':'09:00', 'notification_backup_failed':True,
    'notification_reminder_minutes':360, 'notification_recovery':True,
    'notify_task_timeout_seconds':45,
    'category_navigation_order':[],
    'public_list_logo_width':56, 'public_detail_logo_width':88, 'public_sibling_logo_width':32,
    'public_show_downloads':True, 'public_download_title':'节目单下载',
    'public_xml_label':'完整节目单', 'public_gzip_label':'压缩节目单',
    'public_download_note':'抓取完成后自动更新。',
    'public_show_help':True, 'public_help_title':'接口与使用说明', 'public_help_open':False,
    'public_help_text':'选择分类或搜索频道，点击频道名称查看每日节目。播放器可使用上方 XMLTV 文件地址。',
    'public_show_stats':True, 'public_stats_title':'数据概况',
    'public_show_channel_count':True, 'public_channel_label':'频道总数',
    'public_show_enabled_count':False, 'public_enabled_label':'已启用频道',
    'public_show_programme_count':True, 'public_programme_label':'节目记录',
    'public_stats_note':'节目内容以实际采集结果为准。',
    'public_show_notice':False, 'public_notice_title':'站点公告', 'public_notice_text':'',
    'public_show_footer':True, 'public_footer_text':'EPG Console · 节目数据由所选来源提供',
    'public_show_admin_link':True, 'public_admin_link_label':'后台管理',
    'public_search_placeholder':'搜索频道名称、tvg-name 或 tvg-id', 'public_search_button':'搜索频道',
    'public_empty_text':'暂无匹配频道。可以切换分类或搜索其他名称。',
    'public_detail_note':'',
    'catalog_bootstrap_new_sources':True, 'catalog_refresh_on_restart':False,
    'source_concurrency':3,
    'catalog_retry_failed_on_restart':True, 'catalog_sources':[],
    'catalog_retries':1, 'catalog_retry_delay_seconds':1, 'catalog_task_timeout_seconds':3600,
    'xmltv_source_timeout_seconds':120, 'xmltv_task_timeout_seconds':3600,
    'auto_retry_failures':False,'failure_retry_minutes':30,'failure_retry_rounds':3,'failure_retry_batch_size':50,
    'quality_check':False,'quality_min_percent':50,'quality_min_old_count':10,'quality_gap_minutes':0,
    'auto_backup':False,'backup_hour':4,'backup_time':'04:00','backup_keep':5,
    'cleanup_time':'',
    'auto_cleanup':False,'cleanup_log_days':14,'cleanup_cache_days':2,
    'daily_first_full_refresh':False,
    'enable_recrawl':True,
    'tvmao_fetch_descriptions':False,
    'traditional_to_simplified':True,
    'crawl_days':2, 'export_days':2, 'recrawl_days':1, 'refresh_existing':False, 'retries':3, 'retry_delay_seconds':1, 'fallback':True,
    'retain_days':14, 'enable_retention':False, 'title_suffix':'', 'description_suffix':'',
    'preview_timeout':15, 'preview_cache_seconds':60, 'preview_error_cache_seconds':15,
    'preview_concurrency':3, 'preview_rows':500, 'preview_previous_day':True, 'fetch_previous_day':True,
    'preview_past_days':7, 'preview_future_days':7,
    'xmltv_download_mib':100, 'xmltv_expanded_mib':512, 'xmltv_max_programmes':2000000,
    'xmltv_download_seconds':90, 'xmltv_connect_seconds':10, 'xmltv_read_seconds':20,
    'xmltv_retain_days':7,
    'xmltv_snapshot_keep':2, 'xmltv_snapshot_grace_seconds':3600,
    'site_name':'EPG 节目单', 'admin_name':'EPG 控制台', 'catalog_search_limit':50,
    'task_log_bytes':24000, 'task_poll_seconds':2,
    'export_include_placeholder':True,'export_include_logos':False,'export_include_descriptions':True,
    'export_generator_info_url':'','export_display_name':'tvg_name',
    'cc_categories':['央视','卫视'], 'local_categories':['数字付费','辽宁','山东','湖北','四川'],
    'overseas_categories':['香港','澳门','台湾','海外'],
    'all_filename':'all.xml', 'cc_filename':'cc.xml', 'local_filename':'difang.xml', 'overseas_filename':'gat.xml',
    'exclude_categories':[], 'include_channels':[],
    'git_push_enabled':False, 'git_push_auto':False, 'git_push_provider':'github',
    'git_push_owner':'', 'git_push_repo':'', 'git_push_branch':'main', 'git_push_token':'',
    'git_push_path':'', 'git_push_files':['all','all_gz','cc','cc_gz','local','local_gz','overseas','overseas_gz'],
    'git_push_message':'更新 EPG 节目单 {date}', 'git_push_author_name':'', 'git_push_author_email':'',
    'git_push_timeout_seconds':60,
    'code_update_github_accelerators':[],
}
REMOVED_OPTIONS = frozenset({
    'web_api_enabled',
    'web_rate_limit_enabled',
    'web_rate_limit_per_minute',
    'web_key_required',
})


def options(config=None):
    if config is None:
        from .runtime_config import get_config
        config=get_config()
    saved=config.options or {}
    result={**DEFAULTS, **saved}
    for key, fallback in (
        ('gap_filler_title', '精彩继续'),
        ('midnight_start_title', '开始'),
    ):
        result[key] = str(result.get(key) or '').strip() or fallback
    result['fill_midnight_start'] = bool(
        result.get('fill_midnight_start', True)
    )
    accelerators = result.get('code_update_github_accelerators')
    if isinstance(accelerators, str):
        result['code_update_github_accelerators'] = [
            line.strip() for line in accelerators.splitlines() if line.strip()
        ]
    elif not isinstance(accelerators, list):
        result['code_update_github_accelerators'] = []
    for key in REMOVED_OPTIONS:
        result.pop(key, None)
    if 'backup_time' not in saved:
        result['backup_time']=f"{result['backup_hour']:02d}:00"
    return result


def request_options(request):
    """Read one consistent set of display and access options per HTTP request."""
    if not hasattr(request, '_epg_options'):
        from .runtime_config import get_config
        config = get_config()
        request._epg_config = config
        request._epg_options = options(config)
    return request._epg_options


def apply_legacy(config=None):
    from utils import general
    opts=options(config)
    general.crawl_info.update(max_crawl_days=opts['crawl_days'],gen_xml_days=opts['export_days'],
        del_days=opts['retain_days'],recrawl_days=opts['recrawl_days'],retry_crawl_times=opts['retries'],change_source=int(opts['fallback']))
    general.xmlinfo['all']['basename']=opts['all_filename']
    for key,prefix in [('yangwei','cc'),('difang','local'),('oversea','overseas')]:
        general.xmlinfo[key].update(basename=opts[prefix+'_filename'],sortname=opts[prefix+'_categories'])
    general.in_exclude_channel.update(xml=opts['exclude_categories'],include_xml=opts['include_channels'])
    general.add_info_title=opts['title_suffix']; general.add_info_desc=opts['description_suffix']
    return opts
