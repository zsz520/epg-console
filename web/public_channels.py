"""Public channel pages share stored programme data with the existing Web API."""
import datetime
from urllib.parse import urlencode
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.db.models import Q
from .models import Channel, Epg
from .options import options


def channel_url(channel, day=None, group=''):
    url = reverse('public-channel', args=[channel.pk])
    params = {}
    if day:
        params['date'] = day.isoformat()
    if group:
        params['group'] = group
    return url + ('?' + urlencode(params) if params else '')


def closed():
    response = HttpResponse('Web API（网页节目详情）已由管理员关闭。', status=403, content_type='text/plain; charset=utf-8')
    response['Cache-Control'] = 'no-store'
    return response


def detail(request, pk=None, name=None):
    if not options()['web_api_enabled']:
        return closed()
    channels = Channel.objects.filter(ineed=1, has_epg=1)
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
    import re
    try:
        match = re.fullmatch(r'(\d{4})-?(\d{2})-?(\d{2})', raw)
        if not match:
            raise ValueError
        day = datetime.date(*map(int, match.groups()))
    except ValueError:
        return HttpResponse('date 应为有效的 YYYYMMDD 或 YYYY-MM-DD 日期。',status=400)
    return render_channel(request, channel, day, Epg.get_single_epg(Epg, channel, day))


def render_channel(request, channel, day, records, empty_message=''):
    from .channel_categories import matching
    from .ordering import ordered_channels
    from .catalog import SOURCE_NAMES
    categories = channel.category_names
    group = request.GET.get('group', '')
    group = group if group in categories else (categories[0] if categories else '')
    siblings = Channel.objects.filter(ineed=1, has_epg=1)
    if group:
        siblings = siblings.filter(matching([group]))
    siblings = list(ordered_channels(siblings))
    for sibling in siblings:
        sibling.public_url = channel_url(sibling, day, group)
    # Offer existing snapshots and adjacent days, including dates without data.
    dates = set(Epg.objects.filter(channel_id=str(channel.pk)).order_by('-program_date')
                .values_list('program_date',flat=True).distinct()[:62])
    today = timezone.localdate()
    dates.add(day)
    for anchor in (day, today):
        for delta in (-1,0,1,2):
            try:
                dates.add(anchor + datetime.timedelta(days=delta))
            except OverflowError:
                pass
    weekdays = ('周一','周二','周三','周四','周五','周六','周日')
    date_tabs = [{'day':value,'weekday':weekdays[value.weekday()],
                  'active':value==day,'today':value==today,
                  'url':channel_url(channel,value,group)} for value in sorted(dates)]
    current = timezone.localtime().strftime('%H:%M')
    source = next((row.get('source') for row in records if row.get('source')),channel.source)
    for row in records:
        row['on_air'] = bool(day == today and row.get('starttime','99:99') <= current
                            and not row.get('end_missing')
                            and (row.get('end_next_day') or current < row.get('endtime','00:00')))
    return render(request, 'public/programme.html', {
        'channel':channel,'selected_day':day,'date_tabs':date_tabs,'siblings':siblings,
        'sibling_group':group,'epgs':records,'programme_count':len(records),
        'source':SOURCE_NAMES.get(source,source),
        'on_air_programme':next((row for row in records if row['on_air']), None),
        'empty_message':empty_message or '该日期暂无已采集节目，可切换其他日期。',
        'title':f'{channel.name} · {day.isoformat()}',
    })
