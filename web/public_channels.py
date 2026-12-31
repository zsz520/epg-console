"""Public channel detail pages rendered from stored programme data."""
import datetime
import re
from urllib.parse import urlencode
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.db.models import Q
from .models import Channel, Epg
from .options import request_options
from .public_access import filter_channels, is_administrator, private_response, visible_names


def source_visible(request):
    return is_administrator(request) or bool(request_options(request)['public_show_source'])


def completion_visible(request):
    return (
        is_administrator(request)
        or bool(request_options(request)['public_show_completion_notes'])
    )


def parse_day(raw):
    if not re.fullmatch(r'\d{8}|\d{4}-\d{2}-\d{2}', raw):
        raise ValueError
    return datetime.date.fromisoformat(raw)


def channel_url(channel, day=None, group=''):
    url = reverse('public-channel', args=[channel.pk])
    params = {}
    if day:
        params['date'] = day.isoformat()
    if group:
        params['group'] = group
    return url + ('?' + urlencode(params) if params else '')


def detail(request, pk=None, name=None):
    channels = filter_channels(Channel.objects.filter(ineed=1, has_epg=1), request)
    if pk is not None:
        channel = channels.filter(pk=pk).first()
    else:
        exact = list(channels.filter(Q(name=name)|Q(tvg_name=name)|Q(tvg_id=name))[:2])
        if len(exact) > 1:
            return HttpResponse('存在同名频道，请从首页选择具体频道。', status=409)
        channel = exact[0] if exact else None
    if channel is None:
        raise Http404('没有此频道')
    raw = request.GET.get('date', timezone.localdate().isoformat())
    try:
        day = parse_day(raw)
    except ValueError:
        return HttpResponse('date 应为有效的 YYYYMMDD 或 YYYY-MM-DD 日期。',status=400)
    return render_channel(request, channel, day, Epg.get_single_epg(Epg, channel, day))


def render_channel(request, channel, day, records, empty_message=''):
    from .channel_categories import matching
    from .ordering import ordered_channels
    from .catalog import SOURCE_NAMES
    opts = request_options(request)
    public_channels = filter_channels(Channel.objects.filter(ineed=1, has_epg=1), request)
    if not public_channels.filter(pk=channel.pk).exists():
        raise Http404('没有此频道')
    categories = visible_names(channel.category_names, request)
    group = request.GET.get('group', '')
    group = group if group in categories else (categories[0] if categories else '')
    siblings = public_channels
    if group:
        siblings = siblings.filter(matching([group]))
    siblings = list(ordered_channels(siblings))
    for sibling in siblings:
        sibling.public_url = channel_url(sibling, day, group)
    today = timezone.localdate()
    history_days = max(0, int(opts['preview_past_days']))
    future_days = max(0, int(opts['preview_future_days']))
    start = today - datetime.timedelta(days=history_days)
    end = today + datetime.timedelta(days=future_days)
    # Show stored dates inside the configured preview history/future window.
    # Keep an explicitly requested date even when it is outside that window.
    dates = set(Epg.objects.filter(
        channel_id=str(channel.pk),
        program_date__range=(start, end),
    ).values_list('program_date', flat=True).distinct())
    dates.add(day)
    weekdays = ('周一','周二','周三','周四','周五','周六','周日')
    date_tabs = [{'day':value,'weekday':weekdays[value.weekday()],
                  'active':value==day,'today':value==today,
                  'url':channel_url(channel,value,group)} for value in sorted(dates)]
    current = timezone.localtime().strftime('%H:%M')
    source = (next((row.get('source') for row in records if row.get('source')), channel.source)
              if source_visible(request) else '')
    actual = [row for row in records if not row.get('gap_filler') and row.get('title') != '精彩继续']
    for row in actual:
        row['on_air'] = bool(day == today and row.get('starttime','99:99') <= current
                            and not row.get('end_missing')
                            and (row.get('end_next_day') or current < row.get('endtime','00:00')))
    response = render(request, 'public/programme.html', {
        'channel':channel,'public_category_names':categories,'selected_day':day,'date_tabs':date_tabs,'siblings':siblings,
        'sibling_group':group,'epgs':records if actual else [],
        'programme_count':len(actual),
        'source':SOURCE_NAMES.get(source,source),
        'show_completion_notes':completion_visible(request),
        'on_air_programme':next((row for row in actual if row['on_air']), None),
        'empty_message':empty_message or '该日期暂无已采集节目，可切换其他日期。',
        'title':f'{channel.name} · {day.isoformat()}',
    })
    return private_response(response)
