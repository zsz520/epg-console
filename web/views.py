from django.shortcuts import render
from django.http import HttpResponse, FileResponse, Http404, JsonResponse
from web.models import Channel, Epg
from utils.general import noepgjson, crawl_info, root_dir
from utils.aboutdb import get_html_info
import datetime, re, json, os
from dateutil import tz
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, unquote_plus, urlencode, parse_qs

tz_sh = tz.gettz("Asia/Shanghai")


def index(request, category=''):
    from .options import apply_legacy
    opts=apply_legacy()
    crawl_days = crawl_info["gen_xml_days"]
    from django.utils import timezone
    today = timezone.localdate()
    start_date = (
        today
        .strftime("%Y{y}%m{m}%d{d}")
        .format(y="年", m="月", d="日")
    )
    start_date_no = today.strftime("%Y%m%d")
    end_date_date = today + datetime.timedelta(days=crawl_days - 1)
    end_date = (
        (end_date_date).strftime("%Y{y}%m{m}%d{d}").format(y="年", m="月", d="日")
    )
    info = get_html_info(end_date_date)
    from .categories import filter_category, PRESETS
    from django.db.models import Q
    channels = filter_category(info['channels'], category, request.GET.get('sort', ''))
    from .ordering import ordered_channels
    query = request.GET.get('q', '').strip()[:100]
    if query:
        channels = channels.filter(Q(name__icontains=query) | Q(tvg_name__icontains=query) | Q(tvg_id__icontains=query))
    from .public_status import CHOICES, filter_status
    status = request.GET.get('status', '')
    status = status if status in dict(CHOICES) else ''
    channels = filter_status(channels, status, today, opts)
    label = next((label for key, label, _ in PRESETS if key == category), request.GET.get('sort', '') or '全部频道')
    channel_no = info["channels"].count()
    epg_no = info["epg_no"]
    channels=ordered_channels(channels)
    visible_count=channels.count()
    page=None
    if opts['public_page_size']:
        from django.core.paginator import Paginator
        page=Paginator(channels,opts['public_page_size']).get_page(request.GET.get('page'))
        channels=page.object_list
    channels = list(channels)
    from django.db.models import Count, Max
    stats = {row['channel_id']:row for row in Epg.objects.filter(channel_id__in=[str(ch.pk) for ch in channels])
             .values('channel_id').annotate(total=Count('pk', filter=Q(program_date=today)),latest=Max('program_date'))}
    for channel in channels:
        channel.public_programme_count = stats.get(str(channel.pk),{}).get('total',0)
        channel.public_last_date = stats.get(str(channel.pk),{}).get('latest')
    params=request.GET.copy()
    params.pop('page',None)
    pagination_query=params.urlencode()
    ret = {
        "channel_no": channel_no,
        "channel_total": Channel.objects.count(),
        "crawl_day": crawl_days,
        "epg_no": epg_no,
        "start_date": start_date,
        "start_date_no": start_date_no,
        "end_date": end_date,
        "channels": channels,
        'channel_page':page,
        'channel_offset':page.start_index()-1 if page else 0,
        'pagination_query':pagination_query+'&' if pagination_query else '',
        'category_label': label,
        'category_key': category,
        'visible_channel_count': visible_count,
        'search_query': query,
        'status_choices':CHOICES, 'selected_status':status,
        "root_dir": root_dir,
        "n": 0,
    }
    return render(request, "public/index.html", context=ret)


def download(requests, title):
    from django.http import HttpResponseNotAllowed
    from django.utils.cache import get_conditional_response
    from django.utils.http import http_date
    import hashlib
    if requests.method not in ('GET','HEAD'):
        return HttpResponseNotAllowed(['GET','HEAD'])
    if title != os.path.basename(title) or title in ('.', '..'):
        raise Http404
    # Keep existing player subscriptions on the current complete export.
    if title in ('all.xml','all.xml.gz'):
        from .options import options
        title=options()['all_filename'] + ('.gz' if title.endswith('.gz') else '')
    try:
        file = open(os.path.join(root_dir, title), "rb")
    except (FileNotFoundError, IsADirectoryError):
        raise Http404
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
    from .options import options
    opts = options()
    def respond(data, status=200):
        return JsonResponse(data, status=status, json_dumps_params={
            'ensure_ascii':False, 'indent':2 if opts['diyp_pretty_json'] else None})
    if not opts['diyp_enabled']:
        response = respond({'error':'DIYP 接口已由管理员关闭。'},status=403)
        response['Cache-Control']='no-store'
        return response
    from .options import apply_legacy
    from django.utils import timezone
    opts = apply_legacy()
    raw_date = (request.GET.get('date') or '').strip() or timezone.localdate().strftime('%Y%m%d')
    try:
        date_parts = re.fullmatch(r'(\d{4})-?(\d{2})-?(\d{2})', raw_date)
        if not date_parts:
            raise ValueError
        datetime.date(*map(int, date_parts.groups()))
    except ValueError:
        return respond({'error': 'date 应为有效的 YYYYMMDD 或 YYYY-MM-DD 日期'}, status=400)

    # Preserve a literal '+' in names such as CCTV5+, as well as encoded %2B.
    query_params = parse_qs(request.META.get('QUERY_STRING','').replace('+','%2B'), keep_blank_values=True)
    tvg_names = (query_params.get('ch',[''])[0]).strip() or opts['diyp_default_channel']
    tvg_name = tvg_names
    resolved_channel_id = None
    if not Channel.get_spec_channel_strict(Channel,tvg_name).exists():
        if opts['diyp_regex_enabled']:
            from .channel_regex import lookup
            try:
                matches = lookup(tvg_names)
            except ValueError as exc:
                return respond({'error':str(exc)}, status=400)
            except RuntimeError as exc:
                return respond({'error':str(exc)}, status=503)
            if len(matches)>1:
                return respond({'error':'频道名称命中多个正则，请使用精确 tvg-name / tvg-id 或调整规则。'},status=409)
            resolved_channel_id = matches[0] if matches else None
        if resolved_channel_id is None:
            tvg_name = standardize_channel_name(tvg_name, opts)
    request.GET = request.GET.copy()
    request.GET['ch'] = tvg_name
    request.GET['date'] = raw_date
    tvg_date = raw_date
    ret = single_channel_epg(request, resolved_channel_id=resolved_channel_id)
    if ret.get('error_status'):
        return respond({'error':ret['msg']}, status=ret['error_status'])
    ret_epgs = ret["epgs"]
    datas = []
    for epg in ret_epgs:
        epg1 = {
            "start": epg["starttime"],
            "end": epg["endtime"],
            "title": epg["title"],
            "desc": epg["descr"],
        }
        datas.append(epg1)

    from urllib.parse import urljoin, urlsplit
    from .logo_views import base_url
    try:
        base = base_url(request) + '/'
    except ValueError:
        base = request.build_absolute_uri('/')
    try:
        icon = urljoin(base, ret.get('logo') or '')
        parts = urlsplit(icon)
        valid_icon = bool(ret.get('logo')) and parts.scheme in ('http','https') and bool(parts.hostname) and not parts.username and not parts.password
    except ValueError:
        valid_icon = False
    if not valid_icon:
        icon = ''
    ret1 = {
        "tvg_name": tvg_names,
        "tvg_date": tvg_date,
        "channel_name": ret["channel"],
        "date": ret["epg_date"].strftime("%Y-%m-%d"),
        "url": opts['diyp_info_url'] or base,
        "icon": icon,
        "epg_data": datas,
    }
    return respond(ret1)


# WEB查询某频道信息接口
def web_single_channel_epg(request):
    from .options import options
    if not options()['web_api_enabled']:
        response = HttpResponse('Web API（网页节目详情）已由管理员关闭。',status=403,content_type='text/plain; charset=utf-8')
        response['Cache-Control']='no-store'
        return response
    ret = single_channel_epg(request)
    if ret.get('error_status'):
        return HttpResponse(ret['msg'], status=ret['error_status'], content_type='text/plain; charset=utf-8')
    channel = Channel.objects.filter(pk=ret.get('channel_id')).first()
    if channel is None:
        raise Http404('没有此频道')
    from .public_channels import render_channel
    return render_channel(request, channel, ret['epg_date'], ret['epgs'], ret['msg'])


# 请求某个频道数据的通用接口
def single_channel_epg(request, resolved_channel_id=None):
    from django.utils import timezone
    tvg_name = request.GET.get('ch', '')
    need_date = timezone.localdate()
    result = {'success': 0, 'msg': '', 'epgs': [], 'channel': tvg_name or '未提供',
              'tvg_name': tvg_name, 'epg_date': need_date, 'source': '', 'channel_id': None, 'logo':''}
    channel_id = request.GET.get('channel_id') if request.path == '/api/web/' else resolved_channel_id
    if request.method != 'GET' or not (tvg_name or channel_id):
        return {**result, 'msg': '请提供频道名称或有效的频道链接。', 'error_status': 400}
    raw_date = request.GET.get('date', need_date.strftime('%Y%m%d'))
    date_match = re.fullmatch(r'(\d{4})-?(\d{2})-?(\d{2})', raw_date)
    try:
        if not date_match:
            raise ValueError
        need_date = datetime.date(*map(int, date_match.groups()))
    except ValueError:
        return {**result, 'msg': 'date 应为有效的 YYYYMMDD 或 YYYY-MM-DD 日期。', 'error_status': 400}
    result['epg_date'] = need_date
    if channel_id is not None:
        try:
            channels = Channel.objects.filter(pk=int(channel_id))
        except (ValueError, TypeError, OverflowError):
            return {**result, 'msg': '频道链接无效。', 'error_status': 400}
    else:
        if tvg_name in ['CCTV5 ', 'IPTV5 ', 'IPTV6 ', 'IPTV3 ']:
            tvg_name = tvg_name.strip() + '+'
        channels = Channel.get_spec_channel_strict(Channel, tvg_name)
    channel = channels.first()
    if channel is None:
        return {**result, 'msg': '没有此频道'}
    records = Epg.get_single_epg(Epg, channel, need_date)
    return {**result, 'success': int(bool(records)), 'channel': channel.name,
            'tvg_name': tvg_name or channel.tvg_name, 'epgs': records,
            'source': next((row['source'] for row in records if row.get('source')),channel.source), 'channel_id': channel.pk, 'logo':channel.logo or ''}

def standardize_channel_name(channel, opts=None):
    from .channel_names import normalize_name
    from .options import options
    opts = options() if opts is None else opts
    text = normalize_name(channel, opts)
    if opts['diyp_normalize_enabled'] and opts['diyp_normalize_legacy_aliases']:
        text = channel_xml(text)
    return text


def channel_xml(id, filename=None):
    filename = filename or os.environ.get('EPG_MATCH_FILE', os.path.join(os.path.dirname(os.path.dirname(__file__)), 'epg_match.xml'))
    try:
        # 打开并解析 XML 文件
        tree = ET.parse(filename)
        root = tree.getroot()
        arr = {}

        # 遍历每个 epg 节点
        for epg in root.findall("epg"):
            tvid = epg.find("tvid").text
            epgid = epg.find("epgid").text
            name = epg.find("name").text
            status = epg.find("status").text

            # 跳过状态不为1的条目
            if status != "1":
                continue
            # 处理 name 字段，根据逗号分割并添加到 arr 字典中
            arrData = name.split(",")
            for item in arrData:
                if item.strip() != "":
                    arr[item.strip()] = {"tvid": tvid, "epgid": epgid}

        # 检查映射数组是否为空或者没有对应的 id，则返回原始 id
        if not arr or id not in arr:
            return id

        return arr[id]["epgid"]

    except FileNotFoundError:
        data = {
            "code": 500,
            "msg": "文件获取失败!",
            "name": None,
            "date": None,
            "data": None,
        }
        return json.dumps(data, ensure_ascii=False)  # 返回 JSON 格式的字符串
    except Exception as e:
        data = {"code": 500, "msg": str(e), "name": None, "date": None, "data": None}
        return json.dumps(data, ensure_ascii=False)  # 返回 JSON 格式的字符串



