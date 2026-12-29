# -*- coding:utf-8 -*-
from crawl.source_utils import source_http as requests, programme_result, catalogue_result
import hashlib
import json
import os
import time, datetime, re
from pathlib import Path
from urllib.parse import quote, urljoin
from bs4 import BeautifulSoup as bs

SOURCE_ID = 'tvmao'
SOURCE_NAME = '电视猫'
SOURCE_FUTURE_DAYS = 6
# 桌面网页主接口，失败时用百度/电视猫 JSON 接口兜底；
# 如需 JSON 主接口，改回 get_epgs_tvmao2（两者互相兜底）。

headers = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/106.0.0.0 Safari/537.36",
}

# JSON 接口被限流后暂停 10 分钟，避免每个频道都去撞一次。
_JSON_BLOCKED_UNTIL = [0.0]
_NO_DATA_MSG = "网页没有该日期的节目"
_DETAIL_CACHE = {}
_DETAIL_CACHE_TTL = 24 * 60 * 60
_DETAIL_CACHE_MAX = 2048
_DETAIL_MIN_INTERVAL = 0.15
_DETAIL_LAST_REQUEST = [0.0]


def _clean_description(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:8000]


def _description_from_page(text):
    soup = bs(text, "html.parser")
    content = soup.select_one("div.object-module-content")
    if content:
        description = _clean_description(content.get_text(" ", strip=True))
        if description:
            return description
    meta = soup.select_one('meta[name="description"]')
    if meta:
        description = _clean_description(meta.get("content"))
        description = re.sub(
            r"^(?:电视剧|节目|栏目|纪录片).{0,80}?(?:剧情|栏目)?介绍[:：]\s*",
            "",
            description,
        )
        return description
    return ""


def _detail_cache_directory():
    directory = Path(os.getenv("EPG_DATA_DIR", "/data")) / "cache" / "tvmao-details"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def _detail_cache_file(url):
    name = hashlib.sha256(url.encode("utf-8")).hexdigest() + ".json"
    return _detail_cache_directory() / name


def _detail_disk_get(url):
    path = _detail_cache_file(url)
    try:
        if time.time() - path.stat().st_mtime >= _DETAIL_CACHE_TTL:
            path.unlink(missing_ok=True)
            return ""
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload.get("url") == url:
            return _clean_description(payload.get("description"))
    except (OSError, ValueError, TypeError):
        path.unlink(missing_ok=True)
    return ""


def _prune_detail_disk_cache(directory):
    files = []
    cutoff = time.time() - _DETAIL_CACHE_TTL
    for path in directory.glob("*.json"):
        try:
            modified = path.stat().st_mtime
            if modified < cutoff:
                path.unlink(missing_ok=True)
            else:
                files.append((modified, path))
        except OSError:
            continue
    for _, path in sorted(files, reverse=True)[_DETAIL_CACHE_MAX:]:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _detail_disk_set(url, description):
    if not description:
        return
    path = _detail_cache_file(url)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        temporary.write_text(
            json.dumps({"url": url, "description": description}, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.chmod(0o600)
        os.replace(temporary, path)
        _prune_detail_disk_cache(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _fetch_detail_description(url):
    now = time.monotonic()
    wait = _DETAIL_MIN_INTERVAL - (now - _DETAIL_LAST_REQUEST[0])
    if wait > 0:
        time.sleep(wait)
    try:
        response = requests.get(url, headers=headers, timeout=(5, 10))
        description = _description_from_page(response.text)
    except Exception:
        description = ""
    _DETAIL_LAST_REQUEST[0] = time.monotonic()
    return description


def _remember_detail_description(url, description):
    if not description:
        return
    _DETAIL_CACHE[url] = (time.monotonic(), description)
    if len(_DETAIL_CACHE) > _DETAIL_CACHE_MAX:
        _DETAIL_CACHE.clear()
        _DETAIL_CACHE[url] = (time.monotonic(), description)


def _cached_detail_description(url):
    """Return a valid memory or disk entry without making a network request."""
    cached = _DETAIL_CACHE.get(url)
    if cached and time.monotonic() - cached[0] < _DETAIL_CACHE_TTL:
        return cached[1]
    _DETAIL_CACHE.pop(url, None)
    try:
        description = _detail_disk_get(url)
    except OSError:
        return ""
    _remember_detail_description(url, description)
    return description


def _detail_description(url):
    """Share successful synopses across channels, processes and restarts."""
    description = _cached_detail_description(url)
    if description:
        return description
    try:
        import fcntl
        directory = _detail_cache_directory()
        # Stable bounded lock stripes: unlinking a held lock creates two lock
        # inodes and lets a later process fetch the same URL concurrently.
        lock_path = directory / ("detail-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:2] + ".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            description = _detail_disk_get(url)
            if not description:
                description = _fetch_detail_description(url)
                _detail_disk_set(url, description)
    except OSError:
        # Cache storage is optional; programme data must remain usable without it.
        description = _fetch_detail_description(url)
    _remember_detail_description(url, description)
    return description


def _attach_descriptions(epgs, max_pages=40):
    """Attach synopses while bounding requests from one unusually long page."""
    enabled = os.getenv('TVMAO_FETCH_DESCRIPTIONS', '').strip().lower() in (
        '1', 'true', 'yes', 'on',
    )
    if not enabled:
        for epg in epgs:
            epg["desc"] = ""
        return epgs
    call_cache = {}
    fetched = set()
    for epg in epgs:
        url = epg.pop("_detail_url", "")
        if not url:
            continue
        if url in call_cache:
            epg["desc"] = call_cache[url]
            continue
        if not url.startswith("https://www.tvmao.com/"):
            continue
        description = _cached_detail_description(url)
        if not description and len(fetched) < max_pages:
            fetched.add(url)
            description = _detail_description(url)
        elif not description:
            continue
        call_cache[url] = description
        epg["desc"] = description
    return epgs


def _description_map_by_title(epgs):
    """Carry descriptions across the three fallback programme representations."""
    descriptions = {}
    for epg in epgs:
        title = re.sub(r"[（(]\d+[）)]\s*$", "", str(epg.get("title") or "")).strip()
        if title and epg.get("desc"):
            descriptions.setdefault(title, epg["desc"])
    return descriptions


def _attach_descriptions_from(epgs, descriptions):
    """Copy a known synopsis without making a second detail request."""
    for epg in epgs:
        title = re.sub(r"[（(]\d+[）)]\s*$", "", str(epg.get("title") or "")).strip()
        if title in descriptions:
            epg["desc"] = descriptions[title]
    return epgs


def get_morning_lis(
    url, today
):  # 获取当天上午的lis，如果不是当天，另外处理,today参数为是否当天
    res = requests.get(url, headers=headers, timeout=5)
    res.encoding = "utf-8"
    soup = bs(res.text, "html.parser")
    lis = soup.select("ul#pgrow > li")
    return lis


def get_token():
    url = "https://www.tvmao.com/servlet/accessToken?p=channelEpg"
    res = requests.get(url, headers=headers, timeout=5)
    res.encoding = "utf-8"
    res_json = res.json()
    if res_json[0]:
        success = 1
    else:
        success = 0
    token = res_json[1]
    ret = {
        "success": success,
        "token": token,
    }
    return ret


def _get_epgs_tvmao_html(channel, channel_id, dt, func_arg):
    afternoon_url = "https://www.tvmao.com/servlet/channelEpg"
    time.sleep(4)  # 防止 被BAN
    sleep_time = 10  # 出错时等待时间
    epgs = []
    msg = ""
    success = 1
    ban = 0  # 标识是否被BAN掉了
    today_dt = datetime.datetime.now()
    need_weekday = (
        dt.weekday() + 1
    )  # 需要获取周几的节目可以获取下周数据 w8 下周一 w9下周二
    epg_url_part = "http://m.tvmao.com/program/"
    url = "%s%s-w%s.html" % (epg_url_part, channel_id, need_weekday)
    try:
        nn, lis = 0, []
        while len(lis) == 0:  # 如果没有返回上午节目重新抓取上午节目，防止tvmao不稳定
            today = 1 if today_dt.date() == dt else 0
            lis = get_morning_lis(url, today)
            time.sleep(0.7)
            nn += 1
            if nn > 3:
                break
        time.sleep(0.5)
    except Exception as e:
        msg = "spider-tvmao-get_morning_lis获取上午数据失败！%s" % (e)
        success = 0
        ret = {
            "success": success,
            "epgs": epgs,
            "msg": msg,
            "last_program_date": dt,
        }
        return ret
    for li in lis:
        if "id" in li.attrs:
            continue
        title = li.select("span.p_show")[0].text
        # starttime = li.select('span.epg-row-time')[0].text if len(li.select('span.epg-row-time')) else li.select('span.epg-row-playing')[0].text
        starttime_str = li.select("span.am")[0].text.strip()
        if starttime_str == "直播中" or "正在播出" in starttime_str.strip():
            starttime = today_dt
        else:
            starttime = datetime.datetime.combine(
                dt, datetime.time(int(starttime_str[:2]), int(starttime_str[-2:]))
            )
        link = li.select_one("a[href]")
        epg = {
            "channel_id": channel.id,
            "starttime": starttime,
            "endtime": None,
            "title": title,
            "desc": "",
            "program_date": dt,
            "_detail_url": urljoin("https://www.tvmao.com", link["href"]) if link else "",
        }
        epgs.append(epg)
    try:
        tccc = channel_id.split("-")
        if len(tccc) == 2:
            tc, cc = tccc
        else:
            tc = "digital"
            cc = "-".join(tccc[1:])
        data = {
            "tc": tc,
            "cc": cc,
            "w": need_weekday,
            "token": get_token()["token"],
        }
        res = requests.post(afternoon_url, headers=headers, data=data, timeout=30)
        lss = res.json()[1]
        if res.json()[0] == -2:
            msg = "^v^========被电视猫BAN掉了，等待 %s 秒！" % sleep_time
            # print(msg)
            time.sleep(sleep_time)
            success = 0
            ban = 1
            ret = {
                "success": success,
                "epgs": epgs,
                "msg": msg,
                "last_program_date": dt,
                "ban": ban,
            }
            return ret
        # 因返回时，有时是列表，有时为一段完整的HMTL，分开处理
        if isinstance(lss, str):
            soup = bs(
                lss, "html.parser"
            )  # 20201109以前为一段html,现在改为列表，然后再HTML
            lis1 = soup.select("li")
            for tr in lis1:
                if not tr.find("div"):  # <li id="night">晚间节目</li> 里面有这种的跳过
                    continue
                spans = tr.select("span")
                if len(spans) > 1:
                    if "正在播出" in spans[0].text:
                        title = spans[1].text
                    else:
                        title = spans[1].text
                starttime_str = spans[0].text.replace("正在播出", "").strip()
                starttime = datetime.datetime.combine(
                    dt, datetime.time(int(starttime_str[:2]), int(starttime_str[-2:]))
                )
                epg = {
                    "channel_id": channel.id,
                    "starttime": starttime,
                    "endtime": None,
                    "title": title,
                    "desc": "",
                    "program_date": dt,
                    "super_id": channel.super_id,
                }
                epgs.append(epg)
        else:
            for tr in lss:  # 列表形式的结果
                tr1 = bs(tr["program"], "html.parser")
                title = tr1.text
                # starttime = datetime.datetime.strptime(tr1.a['res'][:16],'%Y-%m-%d %H:%M')#部分结果没有 res，所有不能直接使用
                starttime_str = tr["time"]
                starttime = datetime.datetime.combine(
                    dt, datetime.time(int(starttime_str[:2]), int(starttime_str[-2:]))
                )
                link = tr1.select_one("a[href]")
                epg = {
                    "channel_id": channel.id,
                    "starttime": starttime,
                    "endtime": None,
                    "title": title,
                    "desc": "",
                    "program_date": dt,
                    "_detail_url": urljoin("https://www.tvmao.com", link["href"]) if link else "",
                }
                epgs.append(epg)
    except Exception as e:
        success = 0
        msg = "spider-tvmao-%s" % e
    _attach_descriptions(epgs)
    ret = {
        "success": success,
        "epgs": epgs,
        "msg": msg,
        "last_program_date": dt,
        "ban": 0,
        "source": "tvmao",
    }
    return ret


# 百度搜索结果里的电视猫节目表用的就是这个 JSON 接口，一次返回全天节目，
# 不需要 token。它和网页接口互相兜底：网页主接口失败时用 JSON，JSON 被
# 限流时用网页。电视猫连续请求会返回 [0,""] 或“数据库错误”，按 ban 处理。

def _tvmao_epg_code(channel_id):
    """CCTV-CCTV1 -> CCTV1；NXTV-NXTV1 -> NXTV1；CCTV-CCTV5-PLUS -> CCTV5-PLUS。"""
    id_split = str(channel_id).split("-")
    if len(id_split) == 2:
        return id_split[1]
    if len(id_split) == 3:
        return "-".join(id_split[1:3])
    return str(channel_id)


def _tvmao_day_index(dt):
    """电视猫周序号：1=本周一 … 7=本周日，8=下周一 … 14=下周日。"""
    need_date = dt.date() if isinstance(dt, datetime.datetime) else dt
    now_date = datetime.datetime.now().date()
    monday = now_date - datetime.timedelta(days=now_date.weekday())
    offset = (need_date - monday).days
    if offset < 0 or offset > 13:
        raise ValueError("电视猫只提供本周和下周的节目")
    return offset + 1


def _get_epgs_tvmao_json(channel, channel_id, dt, func_arg):
    epgs = []
    msg = ""
    success = 1
    ban = 0
    need_date = dt.date() if isinstance(dt, datetime.datetime) else dt
    if time.monotonic() < _JSON_BLOCKED_UNTIL[0]:
        return {
            "success": 0,
            "epgs": [],
            "msg": "电视猫JSON接口限流中，改用网页接口",
            "last_program_date": need_date,
            "ban": 1,
            "source": "tvmao",
        }
    try:
        day = _tvmao_day_index(need_date)
        code = _tvmao_epg_code(channel_id)
        url = (
            "https://lighttv.tvmao.com/qa/qachannelschedule?"
            "epgCode=%s&op=getProgramByChnid&epgName=&isNew=on&day=%s"
            % (code, day)
        )
        res = requests.get(url, headers=headers, timeout=10)
        res_j = res.json()
        if not isinstance(res_j, list) or len(res_j) < 2:
            raise ValueError("接口返回格式异常")
        if res_j[0] != 1:
            message = str(res_j[1] or "").strip()
            if not message or "数据库错误" in message:
                _JSON_BLOCKED_UNTIL[0] = time.monotonic() + 600
                return {
                    "success": 0,
                    "epgs": [],
                    "msg": "电视猫JSON接口限流：%s" % (message or "空响应"),
                    "last_program_date": need_date,
                    "ban": 1,
                    "source": "tvmao",
                }
            raise ValueError(message)
        data = res_j[2]
        if not isinstance(data, dict):
            raise ValueError("接口节目结构异常")
        if str(data.get("epgCode") or "").upper() != code.upper():
            raise ValueError("接口返回了其他频道")
        datas = data.get("pro")
        if not isinstance(datas, list):
            raise ValueError("接口节目列表异常")
        for item in datas:
            title = str(item.get("name") or "").strip()
            starttime_str = str(item.get("time") or "").strip()
            match = re.fullmatch(r"(\d{1,2}):(\d{2})", starttime_str)
            if not title or not match:
                continue
            hour, minute = int(match.group(1)), int(match.group(2))
            if hour > 23 or minute > 59:
                continue
            starttime = datetime.datetime.combine(
                need_date, datetime.time(hour, minute)
            )
            epgs.append({
                "channel_id": channel.id,
                "starttime": starttime,
                "endtime": None,
                "title": title,
                "desc": "",
                "program_date": need_date,
            })
        if not epgs:
            success = 0
            msg = "JSON接口没有该日期的节目"
    except Exception as e:
        success = 0
        msg = "spider-tvmao-json-%s" % e
    return {
        "success": success,
        "epgs": epgs,
        "msg": msg,
        "last_program_date": need_date,
        "ban": ban,
        "source": "tvmao",
    }


def _get_epgs_tvmao_desktop(channel, channel_id, dt, func_arg):
    """桌面网页一次给出全天节目（上午 span.am + 下午 span.pm）。"""
    epgs = []
    msg = ""
    success = 1
    ban = 0
    need_date = dt.date() if isinstance(dt, datetime.datetime) else dt
    try:
        day = _tvmao_day_index(need_date)
        channel_id = str(channel_id)
        if "-" in channel_id:
            urls = [
                "https://www.tvmao.com/program/%s-w%s.html" % (channel_id, day),
                "https://www.tvmao.com/program_satellite/%s-w%s.html" % (channel_id, day),
            ]
        else:
            urls = [
                "https://www.tvmao.com/program_satellite/%s-w%s.html" % (channel_id, day),
                "https://www.tvmao.com/program/%s-w%s.html" % (channel_id, day),
            ]
        text = ""
        for url in urls:
            res = requests.get(url, headers=headers, timeout=10)
            res.encoding = "utf-8"
            if res.status_code == 200 and 'id="pgrow"' in res.text:
                text = res.text
                break
        if not text:
            raise ValueError("网页未找到节目表")
        soup = bs(text, "html.parser")
        for li in soup.select("ul#pgrow > li"):
            if li.get("id"):
                continue
            start_node = li.select_one("span.am") or li.select_one("span.pm")
            title_node = li.select_one("span.p_show")
            if not start_node or not title_node:
                continue
            starttime_str = start_node.get_text(strip=True)
            starttime_str = (
                starttime_str.replace("正在播出", "").replace("直播中", "").strip()
            )
            match = re.fullmatch(r"(\d{1,2}):(\d{2})", starttime_str)
            title = title_node.get_text(strip=True)
            if not title or not match:
                continue
            hour, minute = int(match.group(1)), int(match.group(2))
            if hour > 23 or minute > 59:
                continue
            starttime = datetime.datetime.combine(
                need_date, datetime.time(hour, minute)
            )
            link = title_node.select_one("a[href]")
            epgs.append({
                "channel_id": channel.id,
                "starttime": starttime,
                "endtime": None,
                "title": title,
                "desc": "",
                "program_date": need_date,
                "_detail_url": urljoin("https://www.tvmao.com", link["href"]) if link else "",
            })
        if not epgs:
            success = 0
            msg = _NO_DATA_MSG
    except Exception as e:
        success = 0
        msg = "spider-tvmao-desktop-%s" % e
    _attach_descriptions(epgs)
    return {
        "success": success,
        "epgs": epgs,
        "msg": msg,
        "last_program_date": need_date,
        "ban": ban,
        "source": "tvmao",
    }


@programme_result('电视猫')
def get_epgs_tvmao(channel, channel_id, dt, func_arg):
    """网页主接口；失败时用百度电视猫 JSON 接口兜底。"""
    desktop_ret = _get_epgs_tvmao_desktop(channel, channel_id, dt, func_arg)
    if desktop_ret.get("epgs"):
        return desktop_ret
    json_ret = _get_epgs_tvmao_json(channel, channel_id, dt, func_arg)
    if json_ret.get("epgs"):
        _attach_descriptions_from(
            json_ret["epgs"], _description_map_by_title(desktop_ret.get("epgs", []))
        )
        return json_ret
    html_ret = None
    if desktop_ret.get("msg") != _NO_DATA_MSG:
        html_ret = _get_epgs_tvmao_html(channel, channel_id, dt, func_arg)
        if html_ret.get("epgs"):
            _attach_descriptions_from(
                html_ret["epgs"],
                _description_map_by_title(
                    [*desktop_ret.get("epgs", []), *json_ret.get("epgs", [])]
                ),
            )
            return html_ret
    if desktop_ret.get("ban") or (html_ret and html_ret.get("ban")):
        return desktop_ret if desktop_ret.get("ban") else html_ret
    if desktop_ret.get("msg"):
        return desktop_ret
    if html_ret and html_ret.get("msg"):
        return html_ret
    return json_ret


@programme_result('电视猫')
def get_epgs_tvmao2(channel, channel_id, dt, func_arg):
    """JSON 主接口；失败时用网页接口兜底。"""
    json_ret = _get_epgs_tvmao_json(channel, channel_id, dt, func_arg)
    if json_ret.get("epgs"):
        return json_ret
    desktop_ret = _get_epgs_tvmao_desktop(channel, channel_id, dt, func_arg)
    if desktop_ret.get("epgs"):
        return desktop_ret
    html_ret = None
    if desktop_ret.get("msg") != _NO_DATA_MSG:
        html_ret = _get_epgs_tvmao_html(channel, channel_id, dt, func_arg)
        if html_ret.get("epgs"):
            return html_ret
    if desktop_ret.get("ban") or (html_ret and html_ret.get("ban")):
        return desktop_ret if desktop_ret.get("ban") else html_ret
    if desktop_ret.get("msg"):
        return desktop_ret
    if html_ret and html_ret.get("msg"):
        return html_ret
    return json_ret


def channel_logo_tvmao(identifier):
    code=str(identifier).split('-',1)[-1]
    if not re.fullmatch(r'[A-Za-z0-9_+.-]+',code) or code in ('.','..'):
        return ''
    code=quote(code,safe='')
    return f'https://pix1.tvzhe.com/images/logo/channel/{code}/{code}.jpg?1'


@catalogue_result('电视猫')
def get_channels_tvmao():
    url_sort = "https://www.tvmao.com/program/playing/"
    res = requests.get(url_sort, headers=headers, timeout=5)
    res.encoding = "utf-8"
    soup = bs(res.text, "html.parser")
    provinces = {}
    big_sorts = {}
    channels = []
    provinces_more = soup.select("div.province > ul.province-list > li")
    big_sorts_more = soup.select("dl.chntypetab > dd")
    for province_more in provinces_more:
        province = province_more.text.strip().replace("黑龙", "黑龙江")
        province_id = (
            province_more.a["href"].replace("/program/playing/", "").replace("/", "")
        )
        province = {
            province: province_id,
        }
        provinces.update(province)
    for big_sort_more in big_sorts_more:
        sort_name = big_sort_more.text.strip()
        url = big_sort_more.a["href"]
        sort_id = url.replace("/program/playing/", "").replace("/", "")
        if sort_name in provinces or sort_name == "收藏":
            continue
        big_sorts.update({sort_name: sort_id})
    provinces.update(big_sorts)
    sorts = provinces
    n = 0
    for sort_name in sorts:
        url = "https://www.tvmao.com/program/playing/%s" % sorts[sort_name]
        time.sleep(0.5)
        res = requests.get(url, headers=headers, timeout=5)
        res.encoding = "utf-8"
        soup = bs(res.text, "html.parser")
        channel_trs = soup.select("table.timetable > tr")
        n += 1
        for tr in channel_trs:
            tr1 = tr.td.a
            name = tr1["title"]
            href = tr1["href"]
            id = (
                href.replace("/program/", "")
                .replace("/", "-")
                .replace(".html", "")
                .replace("-program_", "")
            )
            id = re.sub(r"-w\d$", "", id)
            res1 = tr1["res"]
            channel = {
                "name": name,
                "id": [id],
                "url": "https://m.tvmao.com/program/%s.html" % id,
                "source": "tvmao",
                # 频道页 img.chnlogo 使用同一频道代码目录；保留代码中的横线和大小写。
                "logo": channel_logo_tvmao(id),
                "desc": "",
                "sort": sort_name,
                "res": res1,
            }
            channels.append(channel)
        print(
            "%s,%s,id:%s,共有频道：%s"
            % (n, sort_name, sorts[sort_name], len(channel_trs))
        )

    return channels
