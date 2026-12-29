"""Shared normalization and reversible day slicing for every programme source."""
import re
from datetime import datetime, time, timedelta
from django.utils import timezone


class ProgrammeDataError(ValueError):
    """Source data that is structurally valid but cannot describe a schedule."""

    health_category = 'data'
    placeholder_schedule = True


def aware(value):
    if not isinstance(value,datetime):
        raise ValueError('来源未返回有效节目时间。')
    if timezone.is_naive(value):
        value=timezone.make_aware(value,timezone.get_current_timezone())
    return timezone.localtime(value)


def prepare(records, strict=False):
    rows=[]
    for raw in records:
        row=dict(raw)
        if strict and not str(row.get('title') or '').strip():
            raise ValueError('节目名称不能为空。')
        row['starttime']=aware(row['starttime'])
        if row.get('endtime'):
            row['endtime']=aware(row['endtime'])
        else:
            row['endtime']=None
            row['end_reason']='missing'
        if row['endtime'] and row['endtime']<=row['starttime']:
            if strict:
                raise ValueError('节目结束时间必须晚于开始时间。')
            row['endtime']=None
            row['end_reason']='invalid'
        if row['endtime'] and (row['endtime']-row['starttime']).days>31:
            if strict: raise ValueError('单个节目跨越超过 31 天，时间数据异常。')
            continue
        row['program_date']=row['starttime'].date()
        rows.append(row)
    rows.sort(key=lambda row:(str(row.get('channel_id','')),row['starttime']))
    if strict:
        unique={}
        for row in rows:
            key=(str(row.get('channel_id')),row['starttime'])
            if key in unique:
                previous=unique[key]
                if (previous['title'],previous['endtime'])!=(row['title'],row['endtime']):
                    raise ValueError('同一频道在同一开始时间存在冲突节目。')
                continue
            unique[key]=row
        rows=list(unique.values())
    for index,row in enumerate(rows[:-1]):
        next_row=rows[index+1]
        if (
            row['endtime'] is None
            and str(row.get('channel_id'))==str(next_row.get('channel_id'))
            and next_row['starttime']>row['starttime']
            and next_row['program_date']==row['program_date']
        ):
            row['endtime']=next_row['starttime']
            row['inferred_end']=True
            row['end_fill_target']='next_start'
    return rows


_PLACEHOLDER_TITLES = frozenset({
    '精彩节目', '电视节目', '节目预告', '节目单', '暂无节目', '无节目',
    '暂无节目单', '精彩继续', '节目安排', '敬请期待', '测试', '测试节目',
    '节目未发布', '未发布', '待更新',
})
_GENERIC_CATEGORY_TITLES = frozenset({
    '节目', '直播', '电视剧', '电影', '动画片', '纪录片', '综艺',
    '新闻节目', '少儿节目', '体育节目', '影视节目', '音乐节目', '戏曲节目',
    '法制节目', '科教节目', '生活节目', '财经节目', '农业节目', '军事节目',
    '纪实节目', '文化节目', '娱乐节目', '广告', '宣传片',
})
_CHANNEL_LABEL_RE = re.compile(r'(?:[一二三四五六七八九十\d]+套|频道|电视台)$')


def _compact_title(value):
    return re.sub(r'[\s\-_·•()（）【】\[\]《》]+', '', str(value or '')).casefold()


def _channel_name_variants(value):
    base = _compact_title(value)
    if not base:
        return set()
    variants = {base}
    for token in ('高清', '超清', '蓝光', 'fhd', 'hd', '4k', '8k', '频道', '电视台', '新闻'):
        for item in list(variants):
            stripped = item.replace(token, '')
            if stripped:
                variants.add(stripped)
    return variants


def _channel_names(channel):
    if channel is None:
        return set()
    if isinstance(channel, str):
        values = [channel]
    elif isinstance(channel, dict):
        values = [channel.get(key) for key in ('name', 'tvg_name', 'tvg_id')]
    else:
        values = [getattr(channel, key, None) for key in ('name', 'tvg_name', 'tvg_id')]
    names = set()
    for value in values:
        names.update(_channel_name_variants(value))
    return names


def _covers_half_day(records):
    intervals = []
    for row in records:
        start = row.get('starttime')
        end = row.get('endtime')
        if not isinstance(start, datetime) or not isinstance(end, datetime) or end <= start:
            return False
        intervals.append((start, end))
    if not intervals:
        return False
    covered = timedelta()
    cursor = None
    for start, end in sorted(intervals):
        if cursor is None or start > cursor:
            covered += end - start
            cursor = end
        elif end > cursor:
            covered += end - cursor
            cursor = end
    return covered >= timedelta(hours=12)


def validate_programme_titles(records, channel=None):
    """Reject collapsed schedules that repeat a placeholder or channel label.

    A real programme title repeated across episodes (for example three episodes
    of the same drama) is valid. Reject only when every slot repeats a known
    placeholder, a channel name/label, a generic category across many slots, or
    the same title covers at least half a day.
    """
    by_day = {}
    for row in records:
        day = row.get('program_date') or row.get('starttime')
        if isinstance(day, datetime):
            day = day.date()
        title = ' '.join(str(row.get('title') or '').split())
        by_day.setdefault(day, []).append((title, row))
    channel_names = _channel_names(channel)
    for day, entries in by_day.items():
        titles = [title for title, _row in entries]
        if len(titles) < 3:
            continue
        distinct = {title.casefold() for title in titles if title}
        if len(distinct) > 1:
            continue
        sample = titles[0][:80]
        compact = _compact_title(sample)
        is_placeholder = not compact or compact in _PLACEHOLDER_TITLES
        is_channel_name = bool(compact) and (
            compact in channel_names
            or bool(_channel_name_variants(sample) & channel_names)
        )
        is_generic_category = (
            len(titles) >= 6 and compact in _GENERIC_CATEGORY_TITLES
        )
        is_channel_label = (
            len(titles) >= 6 and bool(_CHANNEL_LABEL_RE.search(compact))
        )
        is_full_day_repeat = (
            len(titles) >= 12 and _covers_half_day([row for _title, row in entries])
        )
        if (
            is_placeholder or is_channel_name or is_generic_category
            or is_channel_label or is_full_day_repeat
        ):
            raise ProgrammeDataError(
                f'来源返回 {day} 的 {len(titles)} 条节目名称全部相同'
                f'（“{sample}”），疑似异常节目单，已拒绝保存。'
            )


def project(
    records, split=None, date=None, strict=False, fill=None, channel_ids=None,
    date_range=None, *, midnight_fill=None, gap_title=None, midnight_title=None,
):
    """Align days after fetching: yesterday supplies title, today supplies timing.

    Synthetic rows are projections only and never written into raw snapshots.
    Real starts take precedence over previous-day duration and overlapping stops.
    """
    if any(value is None for value in (
        split, fill, midnight_fill, gap_title, midnight_title,
    )):
        from .runtime_config import get_config
        from .options import options
        config=get_config()
        opts=options(config)
        if split is None: split=config.split_midnight
        if fill is None: fill=config.fill_programme_gaps
        if midnight_fill is None:
            midnight_fill=bool(opts.get('fill_midnight_start', True))
        if gap_title is None:
            gap_title=str(opts.get('gap_filler_title') or '').strip() or '精彩继续'
        if midnight_title is None:
            midnight_title=str(opts.get('midnight_start_title') or '').strip() or '开始'
    rows=[]; seen=set()
    for row in prepare(records,strict=strict):
        key=(str(row.get('channel_id','')),row['starttime'],row['endtime'],row.get('title',''))
        if key not in seen:
            rows.append(row); seen.add(key)
    groups={str(key):[] for key in (channel_ids or [])}
    for row in rows:
        groups.setdefault(str(row.get('channel_id','')),[]).append(row)
    result=[]
    for channel_id, original in groups.items():
        if date is not None:
            days=[date]
        elif date_range:
            first,last=date_range
            days=[first+timedelta(days=n) for n in range((last-first).days+1)]
        else:
            days=set()
            for row in original:
                last=(row['endtime']-timedelta(microseconds=1)).date() if row['endtime'] else row['program_date']
                days.update(row['program_date']+timedelta(days=n) for n in range((last-row['program_date']).days+1))
            days=sorted(days)
        for day in days:
            midnight=timezone.make_aware(datetime.combine(day,time.min))
            day_end=timezone.make_aware(datetime.combine(day,time(23,59,59)))
            actual=[dict(row) for row in original if row['program_date']==day]
            # Only a programme whose actual end time passes midnight can carry
            # its title into this day. A normal last programme from yesterday
            # must not be used to fill an early-morning gap.
            previous=[
                row for row in original
                if row['program_date'] < day
                and row.get('endtime')
                and row['endtime'] > midnight
            ]
            carry=max(previous,key=lambda row:row['starttime']) if previous else None
            segments=[]
            if split and carry:
                stop=actual[0]['starttime'] if actual else min(carry['endtime'] or midnight,day_end)
                if stop>midnight:
                    segments.append({**carry,'starttime':midnight,'endtime':stop,
                        'program_date':day,'split_fragment':True,'carry_in':True,'inferred_end':True})
            elif not split:
                # Raw cross-day programmes remain intact; include only coverage
                # here to decide which intervals really need placeholders.
                segments.extend({**row,'starttime':midnight,'endtime':min(row['endtime'],day_end)}
                    for row in previous if row['endtime'] and row['endtime']>midnight)
            for index,row in enumerate(actual):
                next_start=actual[index+1]['starttime'] if index+1<len(actual) else day_end
                end=row['endtime']
                if end is None:
                    end=next_start
                    row['inferred_end']=True
                    row['end_fill_target']=(
                        'day_end' if index+1 >= len(actual) else 'next_start'
                    )
                row['endtime']=min(end,next_start,day_end)
                if end.date()>day: row['split_fragment']=True
                segments.append(row)
            cursor=midnight
            start_gap = bool(
                not carry and actual and actual[0]['starttime'] > midnight
            )
            for segment in segments:
                if not str(segment.get('title') or '').strip(): continue
                start=max(segment['starttime'],cursor)
                end=min(segment['endtime'],day_end)
                if start_gap:
                    if midnight_fill and _visible_gap(cursor,start):
                        result.append(_gap(
                            channel_id, day, cursor, start, midnight_title,
                            reason='midnight',
                        ))
                    start_gap = False
                elif fill and _visible_gap(cursor,start):
                    result.append(_gap(
                        channel_id, day, cursor, start, gap_title,
                        reason='gap',
                    ))
                if end>start:
                    if split: result.append({**segment,'starttime':start,'endtime':end})
                    cursor=end
            if fill and _visible_gap(cursor,day_end):
                result.append(_gap(
                    channel_id, day, cursor, day_end, gap_title, reason='tail',
                ))
    if not split:
        result.extend(row for row in rows if (date is None or row['program_date']==date) and
                      (date_range is None or date_range[0]<=row['program_date']<=date_range[1]))
    result=[
        row for row in result
        if row.get('endtime') is None
        or _visible_gap(row['starttime'],row['endtime'])
    ]
    return sorted(result,key=lambda row:(row['starttime'],str(row.get('channel_id',''))))


def format_day(records, date, *, channel_id=None, config=None, opts=None):
    """Project raw records onto one day and format them for API/public output."""
    if config is None:
        from .runtime_config import get_config
        config=get_config()
    if opts is None:
        from .options import options
        opts=options(config)
    from .text_processing import display_text
    identifiers = (
        [channel_id]
        if channel_id is not None
        else sorted({str(row.get('channel_id','')) for row in records if row.get('channel_id')})
    )
    result=[]
    midnight_fill=bool(opts.get('fill_midnight_start', True))
    gap_title=str(opts.get('gap_filler_title') or '').strip() or '精彩继续'
    midnight_title=str(opts.get('midnight_start_title') or '').strip() or '开始'
    for row in project(
        records,
        split=config.split_midnight,
        fill=config.fill_programme_gaps,
        date=date,
        channel_ids=identifiers,
        midnight_fill=midnight_fill,
        gap_title=gap_title,
        midnight_title=midnight_title,
    ):
        reasons=completion_reasons(row)
        start,end=row['starttime'],row['endtime']
        if row.get('title') == '精彩继续':
            row['gap_filler'] = True
        row.update(
            end_missing=end is None,
            end_next_day=bool(end and end.date()>start.date()),
            starttime=start.strftime('%H:%M'),
            endtime=end.strftime('%H:%M') if end else '23:59',
            title=display_text(row.get('title'),opts)+('' if row.get('gap_filler') else opts['title_suffix']),
            descr=display_text(row.get('descr') or row.get('desc'),opts)+opts['description_suffix'],
            completion_reasons=reasons,
            completion_reason='；'.join(reasons),
        )
        result.append(row)
    return result


def _visible_gap(start,end):
    # All public programme times are shown to the minute. Never expose a
    # segment or placeholder whose two endpoints display as the same minute.
    return end.replace(second=0,microsecond=0)>start.replace(second=0,microsecond=0)


def completion_reasons(row):
    """Human-readable explanations for output-only completion metadata."""
    notes=[]
    if row.get('gap_filler'):
        title=str(row.get('title') or '').strip() or '精彩继续'
        reason=row.get('fill_reason')
        if reason=='midnight':
            notes.append(
                f'凌晨首档缺失：前一天没有可衔接的跨午夜节目，已用“{title}”补全'
            )
        elif reason=='tail':
            notes.append(
                f'当天末尾缺失：暂无后续节目，已用“{title}”补全到当天结束'
            )
        elif reason=='gap':
            notes.append(
                f'普通时段缺失：相邻节目之间暂无可用节目，已用“{title}”补全'
            )
        else:
            notes.append(f'空白时段已用“{title}”补全')
    if row.get('carry_in'):
        notes.append('跨午夜衔接：前一天节目延续到当天，从 00:00 开始显示')
    elif row.get('split_fragment'):
        notes.append('跨午夜节目：按日期分割，当前显示当天的片段')
    if (
        row.get('inferred_end')
        and not row.get('gap_filler')
        and not row.get('carry_in')
    ):
        target=row.get('end_fill_target')
        invalid=row.get('end_reason')=='invalid'
        if target=='day_end':
            if invalid:
                notes.append('结束时间不晚于开始时间：已按当天 23:59 修正')
            else:
                notes.append('缺少结束时间：已按当天 23:59 补全')
        elif target=='next_start':
            if invalid:
                notes.append('结束时间不晚于开始时间：已按下一条节目开始时间修正')
            else:
                notes.append('缺少结束时间：已按下一条节目开始时间推定')
        elif not row.get('split_fragment'):
            notes.append('结束时间已自动推定')
    return notes


def _gap(channel_id,day,start,end,title='精彩继续',reason='gap'):
    return {'channel_id':channel_id,'program_date':day,'starttime':start,'endtime':end,
            'title':title,'descr':'','desc':'','source':'','gap_filler':True,
            'fill_reason':reason}


def merge_previous_context(previous, current, date):
    """Use yesterday only for carry-in; current fetch owns today and its future."""
    midnight=timezone.make_aware(datetime.combine(date,time.min))
    yesterday=date-timedelta(days=1)
    context=[
        row for row in previous
        if yesterday <= aware(row['starttime']).date() < date
        and row.get('endtime')
        and aware(row['endtime']) > midnight
    ]
    current_rows=prepare(current,strict=True)
    # Some sources already include yesterday in the current response.
    current_keys={(str(row.get('channel_id')),row['starttime']) for row in current_rows}
    context=[row for row in context
             if (str(row.get('channel_id')),aware(row['starttime'])) not in current_keys
             and aware(row['starttime'])<midnight]
    return prepare(context+current_rows,strict=True)


def add_previous_context(channel,result,date,identifier,source):
    """Fetch only missing midnight carry-in, without replacing yesterday's snapshot."""
    from .runtime_config import get_config
    from .options import options
    from .models import Epg
    config=get_config()
    if not config.split_midnight or not options(config)['fetch_previous_day'] or not result.get('epgs'):
        return result
    midnight=timezone.make_aware(datetime.combine(date,time.min))
    current=prepare(result['epgs'],strict=True)
    if min(row['starttime'] for row in current)<=midnight or Epg.objects.filter(channel_id=str(channel.pk),starttime__lt=midnight,endtime__gt=midnight).exists():
        return result
    from crawl.spiders import epg_func
    previous=epg_func(channel,identifier,date-timedelta(days=1),source=source)
    if previous.get('epgs'):
        combined=merge_previous_context(previous['epgs'],current,date)
        previous_rows=[
            row for row in combined
            if row['program_date'] == date - timedelta(days=1)
            and row.get('endtime')
            and aware(row['endtime']) > midnight
        ]
        carry=[max(previous_rows,key=lambda row:row['starttime'])] if previous_rows else []
        return {**result,'context_epgs':carry}
    return result
