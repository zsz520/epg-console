"""新增来源示例：复制为 example.py 后，按真实接口修改配置和两个解析函数。

下划线开头文件不注册；完成后保存为 data/sources/example.py，重启 web 容器自动注册。示例地址不可用。
接口示例数据格式见项目根目录《新增来源模板说明.md》。
"""
import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urljoin, urlsplit
import requests

SOURCE_ID = 'example'
SOURCE_NAME = '示例来源'
CHANNELS_URL = 'https://example.invalid/api/channels'
EPG_URL = 'https://example.invalid/api/programmes'
# 可选：后台代理测试只访问此静态地址；替换为来源自身的真实接口。
SOURCE_HEALTH_URL = 'https://example.invalid/api/channels'
# 代理和其他变量在后台“环境变量”配置；Requests 自动使用公共轮换代理。
# 需要自定义变量时在抓取函数中 os.getenv('EXAMPLE_...')，不要输出密码。
ZONE = ZoneInfo('Asia/Shanghai')
HEADERS = {'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'}
# 来源统一使用同一台标时填写完整图片地址；每频道台标优先。
DEFAULT_LOGO = ''


def logo_url(value):
    """相对/协议相对路径转完整 URL；无台标留空，不填网页或自行猜图片。"""
    value=str(value or '').strip()
    if not value:return ''
    url=urljoin(CHANNELS_URL,value)
    return url if urlsplit(url).scheme in ('http','https') else ''


def fetch_json(url, params=None):
    if 'example.invalid' in url:
        raise ValueError('请先填写真实接口地址，并按接口格式修改解析函数。')
    try:
        with requests.get(url, params=params, headers=HEADERS, timeout=(5, 15)) as response:
            if response.status_code != 200:
                hints = {
                    401: '授权无效或已过期。',
                    403: '网站拒绝访问。',
                    404: '接口或频道不存在。',
                    429: '请求过于频繁，请稍后重试。',
                }
                raise ValueError(
                    f'HTTP {response.status_code}：'
                    + hints.get(response.status_code, '源站服务异常。')
                )
            return response.json()
    except requests.exceptions.JSONDecodeError:
        raise ValueError('接口没有返回有效 JSON，可能返回错误或验证页面。') from None
    except requests.Timeout:
        raise ValueError('网络请求超时，请检查连通性或稍后重试。') from None
    except requests.RequestException:
        # 请求异常可能带完整 URL；不要把访问凭据写入任务日志。
        raise ValueError('网络请求失败，请检查 DNS、代理与路由。') from None


def parse_channels(payload):
    """只把接口真实返回的频道字段映射成项目格式，校验由后端统一完成。"""
    rows = payload.get('data') if isinstance(payload, dict) else None
    channels = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        identifier = str(row.get('id') or '').strip()
        name = str(row.get('name') or '').strip()
        if not identifier or not name:
            continue
        channels.append({
            'name': name,
            'id': [identifier],
            'source': SOURCE_ID,
            'sort': str(row.get('category') or '其他'),
            'url': '',
            'logo': logo_url(row.get('logo') or DEFAULT_LOGO),
            'desc': '',
        })
    return channels


def parse_programmes(payload, channel):
    """只映射接口真实返回的节目；日期、冲突、空结果由后端统一处理。"""
    rows = payload.get('data') if isinstance(payload, dict) else None
    programmes = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        try:
            actual_date = datetime.date.fromisoformat(str(row['date']))
            start_time = datetime.time.fromisoformat(str(row['start_time']))
            duration = int(row.get('duration') or 0)
        except (KeyError, TypeError, ValueError):
            continue
        title = str(row.get('title') or '').strip()
        if duration <= 0 or not title:
            continue  # 零时长标记和空标题不是有效节目，交给后端统一过滤。
        start = datetime.datetime.combine(actual_date, start_time, ZONE)
        end = start + datetime.timedelta(seconds=duration)
        programmes.append({
            'channel_id': channel.id,  # 内部数据库编号，不是网站频道 ID！
            'starttime': start,
            'endtime': end,
            'title': title,
            'desc': str(row.get('desc') or ''),
            'program_date': actual_date,
        })
    return programmes


def get_channels_example():
    # 如果真实接口分页，要取齐并验证所有分页后再返回。
    return parse_channels(fetch_json(CHANNELS_URL))


def get_epgs_example(channel, channel_id, dt, func_arg=0):
    dt = dt.date() if isinstance(dt, datetime.datetime) else dt
    try:
        # channel_id 是网站 ID；参数名和请求方法要按真实接口修改。
        payload = fetch_json(EPG_URL, params={'channelId': channel_id, 'date': dt.isoformat()})
        epgs = parse_programmes(payload, channel)
        return {'success': 1, 'epgs': epgs, 'msg': '', 'last_program_date': dt, 'ban': 0}
    except Exception as exc:
        return {'success': 0, 'epgs': [], 'msg': str(exc),
                'last_program_date': dt, 'ban': 0}
