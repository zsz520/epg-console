import datetime
import os
from urllib.parse import parse_qs

from django.core.paginator import Paginator
from django.db.models import Count, Max, Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone

from utils.general import root_dir
from .categories import PRESETS
from .models import Channel
from .options import request_options
from .ordering import ordered_channels
from .public_access import filter_channels, filter_category, private_response, visible_names
from .public_columns import columns
from .public_status import CHOICES, filter_status, real_programmes


def index(request, category=''):
    opts = request_options(request)
    today = timezone.localdate()
    end = today + datetime.timedelta(days=opts['crawl_days'] - 1)
    available = filter_channels(Channel.objects.all(), request, opts)
    public_channels = available.filter(ineed=1, has_epg=1)
    selected = request.GET.get('sort', '')
    channels = filter_category(public_channels, request, category, selected)
    query = request.GET.get('q', '').strip()[:100]
    if query:
        channels = channels.filter(Q(name__icontains=query) | Q(tvg_name__icontains=query) | Q(tvg_id__icontains=query))
    status = request.GET.get('status', '')
    status = status if status in dict(CHOICES) else ''
    channels = ordered_channels(filter_status(channels, status, today, opts))
    label = next((label for key, label, _ in PRESETS if key == category), selected or '全部频道')
    page = None
    if opts['public_page_size']:
        page = Paginator(channels, opts['public_page_size']).get_page(request.GET.get('page'))
        channels = page.object_list
    channels = list(channels)

    desktop_columns = columns(opts['public_columns_desktop'], show_logos=opts['public_show_logos'])
    mobile_columns = columns(opts['public_columns_mobile'], show_logos=opts['public_show_logos'])
    keys = {col['key'] for col in desktop_columns + mobile_columns}
    stats = {}
    if keys & {'programmes', 'latest'}:
        records = real_programmes().filter(channel_id__in=[str(ch.pk) for ch in channels])
        if 'latest' not in keys:
            records = records.filter(program_date=today)
        stats = {row['channel_id']: row for row in records.values('channel_id').annotate(
            total=Count('pk', filter=Q(program_date=today)), latest=Max('program_date'))}
    for channel in channels:
        channel.public_category_names = visible_names(channel.category_names, request)
        summary = stats.get(str(channel.pk), {})
        channel.public_programme_count = summary.get('total', 0)
        channel.public_last_date = summary.get('latest')

    params = request.GET.copy()
    params.pop('page', None)
    pagination_query = params.urlencode()
    epg_no = 0
    if opts['public_show_stats'] and opts['public_show_programme_count']:
        epg_no = real_programmes().filter(channel_id__in=[str(pk) for pk in public_channels.values_list('pk', flat=True)],
                                          program_date__range=(today, end)).count()
    context = {
        'public_columns_desktop': desktop_columns, 'public_columns_mobile': mobile_columns,
        'public_tables_differ': desktop_columns != mobile_columns,
        'channel_no': public_channels.count(), 'channel_total': available.count(), 'epg_no': epg_no,
        'start_date': today.strftime('%Y年%m月%d日'), 'start_date_no': today.strftime('%Y%m%d'),
        'end_date': end.strftime('%Y年%m月%d日'), 'channels': channels, 'channel_page': page,
        'channel_offset': page.start_index() - 1 if page and channels else 0,
        'pagination_query': pagination_query + '&' if pagination_query else '',
        'category_label': label, 'visible_channel_count': page.paginator.count if page else len(channels),
        'search_query': query, 'status_choices': CHOICES, 'selected_status': status,
    }
    return private_response(render(request, 'public/index.html', context))


def download(requests, title):
    from django.http import HttpResponseNotAllowed
    from django.utils.cache import get_conditional_response
    from django.utils.http import http_date
    import hashlib
    if requests.method not in ('GET','HEAD'):
        return HttpResponseNotAllowed(['GET','HEAD'])
    if title != os.path.basename(title) or title in ('.', '..'):
        raise Http404
    from .options import options
    opts = options()
    allowed = set()
    for key in ('all_filename', 'cc_filename', 'local_filename', 'overseas_filename'):
        name = opts.get(key)
        if name:
            allowed.update((name, name + '.gz'))
    if title not in allowed:
        raise Http404
    try:
        file = open(os.path.join(root_dir, title), "rb")
    except (FileNotFoundError, IsADirectoryError):
        raise Http404 from None
    try:
        stat=os.fstat(file.fileno())
        etag='"'+hashlib.sha256(f'{title}:{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}'.encode()).hexdigest()+'"'
        response=get_conditional_response(requests,etag=etag,last_modified=int(stat.st_mtime))
        if response is not None:
            file.close()
        elif requests.method=='HEAD':
            file.close()
            response=HttpResponse()
        else:
            response=FileResponse(file)
        if response.status_code==200:
            response['Content-Length']=str(stat.st_size)
            response['Content-Type']='application/gzip' if title.endswith('.gz') else ('application/xml; charset=utf-8' if title.endswith('.xml') else 'application/octet-stream')
        response['ETag']=etag
        response['Last-Modified']=http_date(stat.st_mtime)
        response['Cache-Control']='no-cache'
        response['X-Content-Type-Options']='nosniff'
    except Exception:
        file.close()
        raise
    return response


def diyp(request):
    from .public_channels import parse_day
    from .public_stats import mark as mark_public_access
    opts = request_options(request)
    raw_type = (request.GET.get('type') or '').strip().lower()
    endpoint = 'icon' if raw_type == 'icon' else 'diyp'
    mark_public_access(request, endpoint)

    def respond(data, status=200):
        return JsonResponse(data, status=status, json_dumps_params={
            'ensure_ascii': False, 'indent': 2 if opts['diyp_pretty_json'] else None})

    if not opts['diyp_enabled']:
        return private_response(respond({'error': 'DIYP 接口已由管理员关闭。'}, status=403))
    if request.method != 'GET':
        return respond({'error': '请使用 GET 查询接口。'}, status=405)
    if raw_type not in ('', 'diyp', 'icon'):
        return respond({'error': 'type 仅支持 diyp 或 icon。'}, status=400)

    # Preserve a literal '+' in names such as CCTV5+, as well as encoded %2B.
    params = parse_qs(request.META.get('QUERY_STRING', '').replace('+', '%2B'), keep_blank_values=True)
    original = params.get('ch', [''])[0].strip() or opts['diyp_default_channel']
    name = standardize_channel_name(original, opts)
    from .logo_views import base_url
    try:
        base = base_url(request) + '/'
    except ValueError:
        base = request.build_absolute_uri('/')
    from .runtime_config import get_config
    config = getattr(request, '_epg_config', None) or get_config()

    if endpoint == 'icon':
        from .diyp_matching import resolve_logo
        try:
            resolved = resolve_logo(
                original,
                name,
                base=base,
                opts=opts,
                config=config,
            )
        except ValueError as exc:
            return respond({'error': str(exc)}, status=400)
        except RuntimeError as exc:
            return respond({'error': str(exc)}, status=503)
        mark_public_access(
            request,
            'icon',
            channel_id=resolved['channel'].pk if resolved['channel'] else 0,
            hit=resolved['matched'],
        )
        return respond({
            'tvg_name': original,
            'channel_name': resolved['channel_name'],
            'icon': resolved['icon'],
        })

    raw_date = (request.GET.get('date') or '').strip() or timezone.localdate().strftime('%Y%m%d')
    try:
        day = parse_day(raw_date)
    except ValueError:
        return respond({'error': 'date 应为有效的 YYYYMMDD 或 YYYY-MM-DD 日期。'}, status=400)
    mark_public_access(request, 'diyp', request_date=day)

    from .diyp_matching import ChannelAmbiguous, resolve as resolve_diyp
    try:
        resolved = resolve_diyp(
            original,
            name,
            day,
            base=base,
            opts=opts,
            config=config,
        )
    except ChannelAmbiguous as exc:
        return respond({'error': str(exc)}, status=409)
    except ValueError as exc:
        return respond({'error': str(exc)}, status=400)
    except RuntimeError as exc:
        return respond({'error': str(exc)}, status=503)
    mark_public_access(
        request,
        'diyp',
        channel_id=resolved['channel'].pk if resolved['channel'] else 0,
        request_date=day,
        hit=bool(resolved['records']),
    )
    data = [
        {
            'start': row['starttime'],
            'end': row['endtime'],
            'title': row['title'],
            'desc': row['descr'],
        }
        for row in resolved['records']
    ]
    return respond({
        'tvg_name': original,
        'tvg_date': raw_date,
        'channel_name': resolved['channel_name'],
        'date': day.isoformat(),
        'url': opts['diyp_info_url'] or base,
        'icon': resolved['icon'],
        'epg_data': data,
    })
def standardize_channel_name(channel, opts=None):
    from .channel_names import normalize_name
    from .options import options
    opts = options() if opts is None else opts
    return normalize_name(channel, opts)
