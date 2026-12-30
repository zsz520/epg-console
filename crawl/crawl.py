# -*- coding:utf-8 -*-
import argparse
import datetime
import os
import sys

import django
from django.utils import timezone
from utils.general import in_exclude_channel
from utils.aboutdb import log
from .spiders import epg_func
from dateutil import tz

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "epg.settings")
django.setup()
from web.models import Channel, Epg
from utils.general import (
    crawl_info,
    xmlinfo,
    dirs,
    noepg,
)

recrawl = 0
cname = 0
crawl_dt = None
save_to_db = 1

tz_sh = tz.gettz("Asia/Shanghai")
# 抓取入口


def _cli_options(argv=None):
    parser = argparse.ArgumentParser(description='抓取 EPG 并生成 XML。')
    parser.add_argument('-r', '--recrawl', action='store_true', help='重新抓取已存在日期')
    parser.add_argument('-n', '--channel', help='只抓取指定频道')
    parser.add_argument('-d', '--date', help='单频道抓取日期 YYYYMMDD')
    parser.add_argument(
        '-s',
        '--save',
        nargs='?',
        const=1,
        type=int,
        choices=(0, 1),
        help='是否保存到数据库；单频道默认不保存',
    )
    args = parser.parse_args(argv)
    if args.date:
        try:
            crawl_date = datetime.datetime.strptime(args.date, '%Y%m%d').date()
        except ValueError:
            parser.error('-d/--date 必须是有效的 YYYYMMDD 日期')
    else:
        crawl_date = timezone.localdate()
    save = args.save if args.save is not None else (0 if args.channel else 1)
    return int(args.recrawl), args.channel or 0, crawl_date, save


def main():
    global recrawl, cname, crawl_dt, save_to_db
    recrawl, cname, crawl_dt, save_to_db = _cli_options(sys.argv[1:])
    from web.failures import failed as record_failure_db
    from web.options import apply_runtime_options
    opts=apply_runtime_options()
    from web.runtime_config import get_config
    config=get_config()
    # Fix the task's date window even if a long crawl crosses midnight.
    run_date=timezone.localdate()
    run_when=timezone.now()
    daily_full=bool(opts['daily_first_full_refresh'] and save_to_db and not cname
        and not os.getenv('EPG_CHANNEL_IDS') and config.last_daily_full_refresh!=run_date)
    if daily_full:
        log(f'{run_date} 每日首次全量重抓：本轮刷新全部启用频道及配置的抓取日期范围。',level=2)
    # log_start = 'crawl-crawl-main '
    log_start = ""
    max_crawl_days = crawl_info["max_crawl_days"]
    recrawl_days = crawl_info["recrawl_days"]
    epgs_no = 0  # 记录最大的节目单条数
    channel_outcomes = {}

    def mark_outcome(channel, success):
        state = channel_outcomes.setdefault(channel.pk, {
            'channel': channel, 'success': False, 'failed': False,
        })
        if success:
            state['success'] = True
        else:
            state['failed'] = True

    def record_failure(channel, day, reason):
        if day > run_date:
            log(
                f'{channel.pk}-{channel.name} {day} 未来日期抓取失败，不记录补抓项：{reason}',
                level=2,
            )
            return
        record_failure_db(channel, day, reason)
        mark_outcome(channel, False)
    # 循环获取每天的数据
    for d in range(max_crawl_days):
        ban_channels = []  # 被BAN掉的频道
        dt = (
            run_date + datetime.timedelta(days=d)
            if not cname
            else crawl_dt
        )
        # 单独使用命令获取某一个频道的信息
        if cname:
            channels = Channel.get_spec_channel(Channel, name=cname)
            max_crawl_days = 1
        else:
            if recrawl and d < recrawl_days:
                recrawl1 = 1
            else:
                recrawl1 = 0
            channels = Channel.get_crawl_channels(Channel, dt, recrawl=recrawl1)
        if opts['enable_recrawl'] and opts['refresh_existing'] and d<recrawl_days:
            channels=Channel.get_crawl_channels(Channel,dt,recrawl=1)
        if daily_full:
            channels=Channel.objects.filter(ineed=1,has_epg=1)
        if os.getenv('EPG_CHANNEL_IDS'):
            channels = Channel.objects.filter(pk__in=[int(x) for x in os.environ['EPG_CHANNEL_IDS'].split(',')], ineed=1, has_epg=1)
        channel_num = 0  # 已经采集的频道数量（成功与不成功都有）
        failed_channels = []  # 获取失败的频道
        success_num = 0  # 获取成功的频道
        channel_queryset_no = 0
        pending_channels = list(channels)
        channel_no = channels.count()  # 所有需要采集的数量
        log(
            "%s\t第%s天 共有：%s 个频道节目表需要获取"
            % (dt.strftime("%Y-%m-%d"), d + 1, channel_no)
        )
        # 循环获取每一频道的数据
        while True:
            if channel_queryset_no >= len(pending_channels):
                break
            channel = pending_channels[channel_queryset_no]
            channel_queryset_no += 1
            channel_num += 1
            if channel_num > max(1, channel_no) * 2:
                log('来源持续拒绝请求，结束本轮，稍后重试。', level=2)
                break
            msg1 = "%s/%s %s-%s" % (channel_num, channel_no, channel.id, channel.name)
            try:
                ret = get_epg(channel, dt, earliest_date=run_date) if daily_full else get_epg(channel, dt)
            except Exception as exc:
                log(f'{channel.name} 来源异常：{exc}', level=2)
                ret = {'success': 0, 'epgs': [], 'msg': str(exc), 'ban': 0, 'source': channel.source}
            if "ban" not in ret:
                ret.update({"ban": 0})
            if save_to_db and not cname:
                from web.empty_channels import record
                record(channel,dt,ret)
            if ret["ban"] == 1:  # 被BAN掉处理方式
                msg2 = "IP已经被BAN，先采集下一频道%s" % ret["msg"]
                msg5 = ""
                if channel.pk not in ban_channels:
                    ban_channels.append(channel.pk)
                    pending_channels.append(channel)
                    msg5 = "稍后在本轮末尾再尝试一次，"
                else:
                    failed_channels.append(f'{channel.pk} {channel.name}')
                    if save_to_db and not cname:
                        record_failure(channel,dt,ret.get('msg') or '来源持续拒绝请求。')
                    msg5 = "第二次仍被拒绝，结束此频道，"
                log("%s,%s,%s,%s" % (log_start, msg1, msg2, msg5))
                continue
            elif (
                ret["ban"] == 0 and channel.pk in ban_channels
            ):  # 已经获取到的就从BAN列表中删除掉
                ban_channels.remove(channel.pk)
            msg2 = "共获取节目数量:%s,%s" % (len(ret["epgs"]), ret["msg"])
            # 如果只是获取某一频道测试，则显示此epgs信息
            if cname:
                msg1 = "测试---%s-%s" % (msg1, channel.source)
                for ep in ret["epgs"]:
                    print("%s\t%s\t%s" % (ep["starttime"], ep["title"], ep["endtime"]))
            if ret['epgs']:
                try:
                    if save_to_db:
                        from web.ingest import save_programmes
                        saved_count = save_programmes(channel, ret,
                            date_range=(run_date,run_date+datetime.timedelta(days=max_crawl_days-1))) if daily_full else save_programmes(channel, ret)
                        log(f'{msg1} 来源 {ret["source"]}：已保存 {saved_count} 条节目。')
                        if saved_count == 1:
                            log(f'{msg1} 警告：{dt} 仅保存 1 条节目，疑似来源只返回当前节目或单条兜底，请核对来源。', level=2)
                        mark_outcome(channel,True)
                    else:
                        log(f'{msg1}：测试模式，未保存。')
                    success_num += 1
                except Exception as exc:
                    failed_channels.append(f'{channel.id} {channel.name}')
                    if save_to_db and not cname:
                        record_failure(channel,dt,exc)
                    log(f'{msg1} 保存失败，已保留原数据：{exc}', level=2)
            else:
                failed_channels.append(f'{channel.id} {channel.name}')
                if save_to_db and not cname:
                    record_failure(channel,dt,ret.get('msg') or '所有来源均未返回节目。')
        if (
            cname
        ):  # 如果测试则只获取需要测试的那天数据,并不再做下面的生成xml及html等工作
            return
        msgn1 = (
            "，获取失败的为：%s" % (",".join(failed_channels))
            if len(failed_channels) > 0
            else ""
        )
        msg_failed = (
            ",%s失败" % (channel_no - success_num)
            if channel_no - success_num > 0
            else ""
        )
        msgn = "第 %s 天，共有%s/%s成功%s%s" % (
            d + 1,
            success_num,
            channel_no,
            msg_failed,
            msgn1,
        )
        log(msgn)
        # 生成xml文件
    if channel_outcomes and save_to_db and not cname:
        from web.channel_failure_disable import record_outcomes
        record_outcomes([
            (state['channel'], state['success'])
            for state in channel_outcomes.values()
            if state['success'] or state['failed']
        ], when=run_when)
    from web.xml_output import compress_xml, export_lock
    with export_lock(dirs["share"]):
        generated = gen_xml_files(xmlinfo)
        for s, xmlgen_ret in generated.items():
            epgs_no1, epgsdir = xmlgen_ret[0], xmlgen_ret[1]
            epgs_no = epgs_no1 if epgs_no1 > epgs_no else epgs_no
            compress_xml(epgsdir)
            log('压缩文件已生成：' + epgsdir + '.gz')
        # 生成test.m3u
        channels = Channel.get_need_channels(Channel, "all")[0]
        gen_test_m3u_ret = gen_test_m3u(channels, dirs["testm3u_dir"])
    if gen_test_m3u_ret[0]:
        log(gen_test_m3u_ret[1])
    if opts['enable_retention']:
        cutoff=timezone.localdate()-datetime.timedelta(days=opts['retain_days'])
        Epg.objects.filter(program_date__lt=cutoff).delete()
    if daily_full:
        from web.models import RuntimeConfig
        from web.runtime_config import clear_config_cache
        RuntimeConfig.objects.filter(pk=config.pk).update(last_daily_full_refresh=run_date)
        clear_config_cache()
        log(f'{run_date} 每日首次全量重抓轮次已完成；今日后续任务恢复常规抓取规则。',level=2)


def crawl_channel(channel_id, run_date, target_date):
    """Fetch one channel/day in an isolated process and return JSON."""
    from web.options import apply_runtime_options
    from web.runtime_config import get_config
    channel=Channel.objects.filter(pk=channel_id,ineed=1,has_epg=1).first()
    if not channel:
        return {'success':0,'epgs':[],'msg':'频道已停用、删除或不再抓取。','ban':0,'source':''}
    config=get_config()
    opts=apply_runtime_options(config)
    no_previous_context = os.getenv('EPG_NO_PREVIOUS_CONTEXT') == '1'
    earliest_date=target_date if no_previous_context else run_date if (
        opts['daily_first_full_refresh']
        and config.last_daily_full_refresh!=run_date
        and not os.getenv('EPG_SOURCE_ONLY')
        and not os.getenv('EPG_CHANNEL_IDS')
    ) else None
    try:
        return get_epg(channel,target_date,earliest_date=earliest_date)
    except Exception as exc:
        return {'success':0,'epgs':[],'msg':str(exc),'ban':0,'source':channel.source}


# 获取节目表的核心程序，包含重试，换源
def get_epg(channel, dt, func_arg=0, earliest_date=None, round_retry=False):
    from .spiders import epg_funcs, refresh_sources
    from web.options import options
    import time
    refresh_sources()
    opts=options()
    round_retry=bool(round_retry or os.getenv('EPG_ROUND_RETRY')=='1')
    attempts=1 if round_retry else max(1,int(opts['retries']))
    from web.catalog import parse_mapping_entries
    from django.core.exceptions import ValidationError
    try:
        configured=parse_mapping_entries(channel.channel_id)
        mappings=[(source,identifier) for source,identifier in configured if source in epg_funcs]
    except ValidationError as exc:
        return {'success':0,'epgs':[],'msg':str(exc),'ban':0,'source':channel.source}
    primary=channel.source
    first=next((index for index,(source,_) in enumerate(mappings) if source==primary),None)
    sources=[mappings[first]] if first is not None else []
    if opts['fallback']:
        sources.extend(pair for index,pair in enumerate(mappings) if index!=first)
    only=os.getenv('EPG_SOURCE_ONLY')
    if only:
        sources=[pair for pair in mappings if pair[0]==only]
    requested=([pair for pair in configured if pair[0]==only] if only else configured
               if opts['fallback'] else [pair for pair in configured if pair[0]==primary])
    unavailable=list(dict.fromkeys(source for source,_ in requested if source not in epg_funcs))
    missing_primary=not only and not any(source==primary for source,_ in configured)
    if not sources:
        return {'success':0,'epgs':[],'msg':'主来源未配置或未注册，且没有可用备用来源。','ban':0,'source':primary}
    ret={'success':0,'epgs':[],'msg':'没有可用节目。','ban':0,'source':primary}
    empty_results = []
    from django.utils import timezone
    target_day = dt.date() if isinstance(dt, datetime.datetime) else dt
    future_date = target_day > timezone.localdate()
    failed_sources=[]
    tried_sources=[]
    primary_error=''
    for source_index,(source,identifier) in enumerate(sources):
        tried_sources.append(source)
        future_unpublished=False
        for attempt in range(1,attempts+1):
            ret=epg_func(channel,identifier,dt,func_arg=func_arg,source=source)
            ret={**ret,'source':source,'source_identifier':identifier}
            from web.empty_channels import is_empty_result, is_future_unpublished_result
            empty = is_empty_result(ret)
            empty_results.append(empty)
            if ret.get('epgs'):
                break
            if ret.get('ban'):
                break
            if future_date and is_future_unpublished_result(ret):
                future_unpublished=True
                if not round_retry:
                    log(
                        f'{channel.pk}-{channel.name}-{source} ({identifier}) '
                        f'第 {attempt}/{attempts} 次获取失败（未来日期尚未发布，不重试）：'
                        f'{ret.get("msg","")}',
                        level=2,
                    )
                break
            if ret.get('placeholder_schedule'):
                if not round_retry:
                    log(
                        f'{channel.pk}-{channel.name}-{source} ({identifier}) '
                        f'第 {attempt}/{attempts} 次获取失败（异常占位节目单，不重复重试）：'
                        f'{ret.get("msg","")}',
                        level=2,
                    )
                break
            if round_retry:
                break
            else:
                log(
                    f'{channel.pk}-{channel.name}-{source} ({identifier}) '
                    f'第 {attempt}/{attempts} 次获取失败：{ret.get("msg","")}',
                    level=2,
                )
            if not round_retry and attempt<attempts and opts['retry_delay_seconds']:
                time.sleep(opts['retry_delay_seconds'])
        if ret.get('epgs'):
            if opts['quality_check']:
                try:
                    from web.programmes import prepare
                    from web.quality import check
                    requested=[row for row in prepare(ret['epgs'],strict=True) if row['program_date']==dt]
                    if not requested:raise ValueError('来源没有返回所需日期的节目。')
                    check(channel,requested)
                except Exception as exc:
                    ret={**ret,'success':0,'epgs':[],'ban':0,'msg':str(exc)}
                    failed_sources.append(source)
                    if source==primary:
                        primary_error=str(exc)
                    log(f'{channel.name}-{source} 完整性检查未通过，继续按 ID 顺序尝试备用来源。',level=2)
                    continue
            try:
                from web.programmes import add_previous_context
                if earliest_date is None or dt>earliest_date:
                    ret=add_previous_context(channel,ret,dt,identifier,source)
            except Exception as exc:
                log(f'{channel.name} 前一日衔接未补充：{type(exc).__name__}',level=2)
            result={
                **ret,
                'tried_sources':list(dict.fromkeys(tried_sources)),
                'failed_sources':list(dict.fromkeys(failed_sources)),
            }
            if not only and source!=primary:
                result['fallback_from']=primary
                result['fallback_reason']=primary_error
            return result
        failed_sources.append(source)
        if source==primary:
            primary_error=str(ret.get('msg') or '')
        if source_index+1<len(sources) and not future_unpublished:
            next_source=sources[source_index+1][0]
            detail=(
                f'：{ret.get("msg","")}'
                if round_retry and ret.get('msg') else ''
            )
            log(
                f'{channel.pk}-{channel.name}：来源 {source} 获取失败，'
                f'自动切换备用来源 {next_source}{detail}',
                level=2,
            )
        elif round_retry and not future_unpublished:
            log(
                f'{channel.pk}-{channel.name}：来源 {source} 本轮获取失败，'
                f'等待同来源整轮结束后统一重试：{ret.get("msg","")}',
                level=2,
            )
    if not ret.get('epgs'):
        ret = {
            **ret, 'success': 0,
            'tried_sources':list(dict.fromkeys(tried_sources)),
            'failed_sources':list(dict.fromkeys(failed_sources)),
        }
        if primary_error:
            ret['primary_error']=primary_error
        if unavailable or missing_primary:
            problems=[]
            if unavailable:problems.append('已配置来源未注册：'+', '.join(unavailable))
            if missing_primary:problems.append('主来源缺少来源 ID：'+str(primary or '未配置'))
            ret={**ret,'error_category':'config',
                 'msg':'；'.join([str(ret.get('msg') or ''),*problems])}
    return {**ret, 'all_sources_empty':not only and not unavailable and not missing_primary and bool(empty_results) and all(empty_results)}


# 生成多个分类的 XML：同一频道只查询、投影和序列化一次，再写入对应文件。
def gen_xml_files(sorts):
    from collections import defaultdict
    from web.options import apply_runtime_options
    from web.xml_output import text as xml_text, attribute as xml_attribute
    from web.programmes import project
    from web.runtime_config import get_config
    from web.text_processing import display_text
    from django.db.models import Count, Q
    from web.channel_categories import matching
    from urllib.parse import urlsplit

    if isinstance(sorts, str):
        sorts = [sorts]
    sorts = list(dict.fromkeys(sorts))
    if not sorts:
        return {}
    if cname:  # 测试时不生成
        return {sort: 0 for sort in sorts}

    config = get_config()
    opts = apply_runtime_options(config)
    add_info_title = opts['title_suffix']
    add_info_desc = opts['description_suffix']
    generator_info_url = str(opts.get('export_generator_info_url') or '').strip()
    xmlhead = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE tv SYSTEM "xmltv.dtd">\n'
    xmlhead += '<tv generator-info-name="EPG Console"'
    if generator_info_url:
        xmlhead += ' generator-info-url=%s' % xml_attribute(generator_info_url)
    xmlhead += '>\n'
    xmlbottom = "</tv>\n"
    get_days = crawl_info["gen_xml_days"]
    today = timezone.localdate()
    need_date = today + datetime.timedelta(days=get_days - 1)
    tz = " +0800"

    def exportable(channel):
        return not (
            bool(set(channel.category_names) & set(in_exclude_channel["xml"]))
            and channel.name not in in_exclude_channel["include_xml"]
            and channel.tvg_name not in in_exclude_channel["include_xml"]
        )

    sort_channels = {}
    visible_ids_by_sort = {}
    channel_sorts = defaultdict(list)
    channel_objects = {}
    all_visible_ids = set()
    for sort in sorts:
        channels = Channel.get_need_channels(Channel, xmlinfo[sort]["sortname"])
        visible = channels[0].exclude(
            matching(opts['exclude_categories'])
            & ~Q(name__in=opts['include_channels'])
            & ~Q(tvg_name__in=opts['include_channels'])
        )
        visible_channels = list(visible.iterator(chunk_size=500))
        visible_ids = [channel.pk for channel in visible_channels]
        visible_ids_by_sort[sort] = visible_ids
        all_visible_ids.update(visible_ids)
        exportable_channels = [
            channel for channel in visible_channels if exportable(channel)
        ]
        sort_channels[sort] = exportable_channels
        for channel in exportable_channels:
            channel_sorts[str(channel.pk)].append(sort)
            channel_objects[channel.pk] = channel

    counts_by_channel = {}
    if all_visible_ids:
        count_rows = (
            Epg.get_epgs(Epg, list(all_visible_ids), need_date)
            .values('channel_id')
            .annotate(total=Count('id'))
            .order_by()
        )
        counts_by_channel = {
            str(row['channel_id']): int(row['total']) for row in count_rows
        }
    for sort in sorts:
        visible_ids = visible_ids_by_sort[sort]
        epg_count = sum(
            counts_by_channel.get(str(channel_id), 0)
            for channel_id in visible_ids
        )
        log(
            "crawl-gen_xml共有：%s 个频道,%s条信息需要生成"
            % (len(visible_ids), epg_count)
        )

    if 'all' in sort_channels:
        master_channels = sort_channels['all']
    else:
        from web.ordering import ordered_channels
        master_channels = list(
            ordered_channels(Channel.objects.filter(pk__in=channel_objects.keys()))
        )
    # Keep only channels that are part of at least one requested export.
    master_channels = [
        channel for channel in master_channels if str(channel.pk) in channel_sorts
    ]

    def channel_xml(channel):
        c = '  <channel id=%s>\n    <display-name lang="zh">%s</display-name>\n' % (
            xml_attribute(channel.xmltv_id),
            xml_text(
                channel.name
                if opts['export_display_name'] == 'name'
                else channel.tvg_name
            ),
        )
        if opts['export_include_logos'] and channel.logo:
            try:
                logo = urlsplit(channel.logo)
                if logo.scheme in ('http', 'https') and logo.hostname:
                    c += '    <icon src=%s/>\n' % xml_attribute(channel.logo)
            except ValueError:
                pass
        return c + '  </channel>\n'

    def programme_xml(row, xmltv_id):
        starttime = row['starttime']
        endtime = row.get('endtime')
        if endtime is None:
            endtime = timezone.make_aware(
                datetime.datetime.combine(row['program_date'], datetime.time(23, 59, 59))
            )
        start = starttime.astimezone(tz=tz_sh).strftime("%Y%m%d%H%M%S") + tz
        end = endtime.astimezone(tz=tz_sh).strftime("%Y%m%d%H%M%S") + tz
        title = display_text(row.get('title'), opts) + (
            '' if row.get('gap_filler') else add_info_title
        )
        title = xml_text(title)
        desc_line = ''
        if opts['export_include_descriptions']:
            desc = display_text(row.get('descr'), opts) + add_info_desc
            if desc.strip():
                desc_line = '    <desc lang="zh">%s</desc>\n' % xml_text(desc)
        return (
            '  <programme channel=%s start="%s" stop="%s">\n'
            '    <title lang="zh">%s</title>\n'
            '%s'
            '  </programme>\n'
            % (xml_attribute(xmltv_id), start, end, title, desc_line)
        )

    files = {}
    temporary = {}
    destinations = {}
    try:
        for sort in sorts:
            xmldir = "%s/%s" % (dirs["share"], xmlinfo[sort]["basename"])
            temporary[sort] = xmldir + '.tmp'
            destinations[sort] = xmldir
            files[sort] = open(temporary[sort], "w", encoding="utf-8")
            files[sort].write(xmlhead)

        for channel in master_channels:
            tag = channel_xml(channel)
            for sort in channel_sorts[str(channel.pk)]:
                files[sort].write(tag)

        noepg_channel = (
            '  <channel id="9999">\n'
            '    <display-name lang="zh">noepg</display-name>\n'
            '  </channel>\n'
        )
        if opts['export_include_placeholder']:
            for sort in sorts:
                files[sort].write(noepg_channel)

        xml_id_by_channel = {
            str(channel.pk): channel.xmltv_id for channel in master_channels
        }
        projected_totals = {sort: 0 for sort in sorts}
        batch_size = 500
        for offset in range(0, len(master_channels), batch_size):
            batch_channels = master_channels[offset:offset + batch_size]
            batch_ids = [channel.pk for channel in batch_channels]
            batch_key = {str(pk) for pk in batch_ids}
            channel_order = {
                str(channel.pk): index
                for index, channel in enumerate(batch_channels)
            }
            epgs = Epg.get_epgs(Epg, batch_ids, need_date)
            projected = project(
                [epg.to_dict() for epg in epgs],
                split=config.split_midnight,
                fill=config.fill_programme_gaps,
                midnight_fill=bool(opts.get('fill_midnight_start', True)),
                gap_title=str(opts.get('gap_filler_title') or '').strip()
                or '精彩继续',
                midnight_title=str(opts.get('midnight_start_title') or '').strip()
                or '开始',
                channel_ids=batch_ids,
                date_range=(today, need_date),
            )
            projected = sorted(
                (
                    row
                    for row in projected
                    if str(row['channel_id']) in batch_key
                    and today <= row['program_date'] <= need_date
                ),
                key=lambda row: (
                    channel_order[str(row['channel_id'])],
                    row['starttime'],
                ),
            )
            batch_chunks = {sort: [] for sort in sorts}
            for row in projected:
                channel_key = str(row['channel_id'])
                target_sorts = channel_sorts.get(channel_key)
                if not target_sorts:
                    continue
                programinfo = programme_xml(
                    row,
                    xml_id_by_channel.get(channel_key, channel_key),
                )
                for sort in target_sorts:
                    batch_chunks[sort].append(programinfo)
                    projected_totals[sort] += 1
            for sort in sorts:
                if batch_chunks[sort]:
                    files[sort].write(''.join(batch_chunks[sort]))

        if opts['export_include_placeholder']:
            for x in range(get_days):
                noepg_program_day = noepg(today + datetime.timedelta(days=x))
                for sort in sorts:
                    files[sort].write(noepg_program_day)

        for sort in sorts:
            files[sort].write(xmlbottom)
            files[sort].close()
        files.clear()
        for sort in sorts:
            os.replace(temporary[sort], destinations[sort])
            log(
                "crawl-gen_xml 已经生成:%s 分类xml文件：%s"
                % (xmlinfo[sort]["sortname"], destinations[sort])
            )
    except Exception:
        for stream in files.values():
            try:
                stream.close()
            except Exception:
                pass
        for path in temporary.values():
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        raise

    return {
        sort: [projected_totals[sort], destinations[sort]]
        for sort in sorts
    }


# 生成某个分类的 XML，保留单文件调用接口。
def gen_xml(sort):
    if cname:  # 测试时不生成
        return 0
    return gen_xml_files([sort])[sort]


def gen_test_m3u(channels, test_dir):
    temporary = str(test_dir) + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8", errors="ignore") as f:
            f.write("#EXTM3U\n")
            n = 0  # 计数，用于随机填写节目源
            for channel in channels:
                n += 1
                logo = channel.logo
                tvgname = channel.tvg_name
                name = channel.name
                grouptitle = ';'.join(channel.category_names)
                channel_id = channel.xmltv_id
                if grouptitle in ["香港", "澳门", "海外"]:
                    grouptitle = "港澳及国外"
                if grouptitle not in ["央视", "卫视", "港澳及国外", "台湾", "数字付费"]:
                    grouptitle = "地方台"

                line = (
                    '#EXTINF:-1 tvg-logo="%s" tvg-id="%s" tvg-name="%s" group-title="%s",%s\n'
                    % (logo, channel_id, tvgname, grouptitle, name)
                )
                line1 = "http://192.168.1.1/%s.ts\n" % (n)
                f.write(line)
                f.write(line1)
        os.replace(temporary, test_dir)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    msg = "生成%s个频道的测试m3u文件：%s" % (channels.count(), dirs["testm3u_dir"])
    return [1, msg]

