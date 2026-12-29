"""Offline diagnostics over stored configuration and real programme intervals."""
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit, unquote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from .catalog import name_key, parse_mapping_entries
from .models import Channel, Channel_list, InspectionReport
from .public_status import daily_coverage

LABELS = {'mapping':'来源映射异常','mapping_duplicate':'来源映射重复',
          'no_category':'未设置分类','no_epg':'未启用节目表',
          'source':'来源未加载','inactive':'来源频道已下架',
          'unverified':'来源频道尚无目录记录','logo':'台标缺失或无效','logo_file':'本地台标文件缺失',
          'duplicate':'疑似同名频道','regex':'正则语法错误','regex_conflict':'正则候选冲突',
          'regex_timeout':'正则体检超时','missing':'当天无节目','overlap':'节目时间重叠',
          'cross_midnight':'跨午夜节目','gap':'节目时间空档','invalid_time':'节目时间无效',
          'sparse':'节目条数异常'}


def inspect(user, scope='enabled', day=None):
    from crawl.source_registry import discover
    from .options import options
    from .channel_regex import validate_pattern, analyse_patterns
    day = day or timezone.localdate()
    channels = list((Channel.objects.all() if scope == 'all' else Channel.objects.filter(ineed=1)).order_by('pk'))
    sources, _ = discover()
    catalog = {(row.source,row.out_channel_id): row.is_alive for row in Channel_list.objects.all()}
    issues, by_name, by_mapping = [], defaultdict(list), defaultdict(list)
    def issue(ch, kind, message, level='warning', fixed=False):
        issues.append({'channel_id':ch.pk,'name':ch.name,'kind':kind,'label':LABELS[kind],
                       'message':message,'level':level,'source':ch.source,
                       'fixed':bool(fixed)})
    for channel in channels:
        by_name[name_key(channel.name)].append(channel)
        if not channel.category_names:
            issue(channel,'no_category','未设置频道分类。','warning')
        if channel.ineed and not channel.has_epg:
            issue(channel,'no_epg','已启用抓取但未勾选“是否有节目表”，不会参与节目抓取。','warning')
        try:
            mapping = parse_mapping_entries(channel.channel_id)
            if not mapping and channel.ineed:
                issue(channel,'mapping','未配置来源频道 ID。','error')
            for source, identity in mapping:
                by_mapping[(source, identity)].append(channel)
                if source not in sources: issue(channel,'source',f'来源 {source} 当前未加载。','error')
                elif (source,identity) in catalog and not catalog[source,identity]:
                    issue(channel,'inactive',f'{source} 的该频道已在目录中标记下架。','error')
                elif (source,identity) not in catalog:
                    issue(channel,'unverified',f'{source} 尚无此 ID 的目录记录；可先刷新目录核实。','info')
            if mapping and channel.source and channel.source not in {source for source,_ in mapping}:
                issue(channel,'mapping','主来源不在已配置的来源 ID 中。','error')
        except ValidationError as exc: issue(channel,'mapping','；'.join(exc.messages),'error')
        if not (channel.logo or '').strip(): issue(channel,'logo','未配置台标，前台将使用占位图。')
        else:
            parsed = None
            try:
                parsed=urlsplit(channel.logo)
                path=unquote(parsed.path)
                if parsed.scheme and (parsed.scheme not in ('http','https') or not parsed.hostname
                                      or parsed.username or parsed.password):
                    raise ValueError
                if not parsed.scheme and not path.startswith('/logo/') and not channel.logo.startswith('//'):
                    raise ValueError
                if parsed.scheme: parsed.port
            except ValueError:
                issue(channel,'logo','台标地址格式无效。');path=''
            if parsed is not None and not parsed.scheme and not parsed.netloc and path.startswith('/logo/'):
                filename = path.removeprefix('/logo/')
                root = Path(settings.DATA_DIR)/'logo'
                target = root/filename
                if (root.is_symlink() or Path(filename).name != filename
                        or target.is_symlink() or not target.is_file()):
                    issue(channel,'logo_file','引用的本地台标不存在；远程台标不在本次联网检测范围。')
        try: validate_pattern(channel.patten)
        except ValidationError as exc: issue(channel,'regex','；'.join(exc.messages),'error')
    for group in by_name.values():
        if len(group)>1:
            for channel in group: issue(channel,'duplicate','同名候选：'+ '、'.join(str(row.pk) for row in group if row.pk!=channel.pk)+'；请确认是否为不同版本。','info')
    for (source, identity), group in by_mapping.items():
        unique = list({channel.pk: channel for channel in group}.values())
        if len(unique) <= 1:
            continue
        for channel in unique:
            peers = '、'.join(
                f'#{row.pk} {row.name}' for row in unique if row.pk != channel.pk
            )
            issue(
                channel,
                'mapping_duplicate',
                f'与 {peers} 使用相同的来源映射 {source}:{identity[:100]}。',
                'info',
            )
    patterns = [(ch.pk,ch.patten) for ch in channels if ch.patten]
    if patterns:
        lookup = {ch.pk:ch for ch in channels}
        try:
            for sample, ids in analyse_patterns([ch.name for ch in channels], patterns):
                for pk in ids:
                    issue(lookup[pk],'regex_conflict',f'样本“{sample}”同时命中规则 {"、".join(map(str,ids))}；精确 ID 查询优先，此项需人工判断。','info')
        except RuntimeError:
            for pk,_ in patterns: issue(lookup[pk],'regex_timeout','正则批量检查超时，请缩小规则；其他体检结果仍有效。')
    opts = options()
    tolerance = opts['public_coverage_gap_minutes'] * 60
    sparse_max = max(1, int(opts['notification_sparse_programme_max'] or 1))
    enabled = {ch.pk: ch for ch in channels if ch.ineed and ch.has_epg}
    for pk, coverage in daily_coverage(enabled, day, check_output=True):
        channel = enabled[pk]
        if not coverage.starts:
            issue(channel, 'missing', f'{day} 没有当天开播的真实节目。', 'error')
        elif coverage.starts <= sparse_max:
            issue(channel, 'sparse',
                  f'{day} 当天仅有 {coverage.starts} 条真实节目，疑似来源只返回当前节目或单条兜底，请核对来源。',
                  'error')
        if coverage.invalid:
            if coverage.output_invalid:
                issue(
                    channel,
                    'invalid_time',
                    f'{coverage.invalid} 条节目缺少结束时间或结束时间不晚于开始时间，'
                    f'接口输出仍有 {coverage.output_invalid} 条未修复。',
                    'error',
                )
            else:
                issue(
                    channel,
                    'invalid_time',
                    f'原始数据有 {coverage.invalid} 条节目缺少结束时间或结束时间不晚于开始时间，'
                    '接口输出已自动补全修复。',
                    'info',
                    fixed=True,
                )
        if coverage.overlaps:
            if coverage.output_overlaps:
                issue(
                    channel,
                    'overlap',
                    f'{coverage.overlaps} 处节目时段重叠，接口输出仍有 '
                    f'{coverage.output_overlaps} 处未修复。',
                    'warning',
                )
            else:
                issue(
                    channel,
                    'overlap',
                    f'原始数据有 {coverage.overlaps} 处节目时段重叠，接口输出已自动裁剪修复。',
                    'info',
                    fixed=True,
                )
        if coverage.cross_midnight:
            issue(
                channel,
                'cross_midnight',
                f'有 {coverage.cross_midnight} 条节目跨越午夜。',
                'info',
            )
        if coverage.starts and coverage.largest_gap > tolerance:
            issue(channel, 'gap', f'最大空档约 {coverage.largest_gap / 60:.1f} 分钟，未计算自动补全时段。')
    active_issues=[row for row in issues if not row.get('fixed')]
    summary=dict(Counter(row['label'] for row in active_issues))
    return InspectionReport.objects.create(user=user,day=day,channel_count=len(channels),issues=issues,summary=summary)
