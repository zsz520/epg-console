"""Persistent, bounded local copies of channel logos."""
import hashlib
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import (
    parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit,
)
from defusedxml import ElementTree as ET

import requests
from django.conf import settings
from django.http import FileResponse, Http404, HttpResponseNotModified
from django.utils.http import http_date, parse_http_date_safe

MAX_BYTES = 5 * 1024 * 1024
LOCAL_NAME = re.compile(r'[^/\\<>:"|?*\x00-\x1f]{1,120}\.(?:png|jpg|gif|webp|ico|bmp|svg)\Z')
NON_ASCII_ESCAPED = re.compile(r'(?:%[89A-Fa-f][0-9A-Fa-f])+')
TYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'gif': 'image/gif',
         'webp': 'image/webp', 'ico': 'image/x-icon', 'bmp': 'image/bmp',
         'svg': 'image/svg+xml'}


def directory():
    root = Path(settings.DATA_DIR) / 'logo'
    if root.is_symlink():
        raise ValueError('logo 目录不能为符号链接。')
    root.mkdir(exist_ok=True)
    return root


@contextmanager
def file_lock():
    with (directory()/'.files.lock').open('a+') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream,fcntl.LOCK_UN)


def local_name(url):
    path = urlsplit(url).path
    name = unquote(path.removeprefix('/logo/'))
    return name if path.startswith('/logo/') and not name.startswith('.') and LOCAL_NAME.fullmatch(name) else None


def image_data(body):
    if body.startswith(b'\x89PNG\r\n\x1a\n') and len(body) >= 33 and body[12:16] == b'IHDR':
        return body, 'png'
    if body.startswith(b'\xff\xd8\xff') and body.endswith(b'\xff\xd9'):
        return body, 'jpg'
    if body[:6] in (b'GIF87a', b'GIF89a') and len(body) >= 14:
        return body, 'gif'
    if body[:4] == b'RIFF' and body[8:12] == b'WEBP' and len(body) >= 20:
        return body, 'webp'
    if body[:4] == b'\x00\x00\x01\x00' and len(body) >= 22:
        return body, 'ico'
    if body[:2] == b'BM' and len(body) >= 54:
        return body, 'bmp'
    # SVGs are common upstream logos. Keep static shapes and local references only.
    if len(body) <= 512 * 1024 and b'<!DOCTYPE' not in body.upper() and b'<!ENTITY' not in body.upper():
        try:
            root = ET.fromstring(body)
            if root.tag not in ('svg', '{http://www.w3.org/2000/svg}svg'):
                raise ValueError
            allowed = {'svg','g','path','rect','circle','ellipse','line','polyline','polygon',
                       'text','tspan','defs','clipPath','mask','linearGradient','radialGradient',
                       'stop','use','title','desc','symbol'}
            for parent in root.iter():
                for child in list(parent):
                    if child.tag.split('}')[-1] not in allowed:
                        parent.remove(child)
                for key, value in list(parent.attrib.items()):
                    short = key.split('}')[-1].lower()
                    if (short.startswith('on') or short in ('base','src')
                            or (short == 'href' and not value.startswith('#'))
                            or re.search(r'(?:https?:|data:|javascript:|@import|expression|url\s*\(\s*(?!#))', value, re.I)):
                        del parent.attrib[key]
            return ET.tostring(root, encoding='utf-8'), 'svg'
        except (ET.ParseError, ValueError):
            pass
    raise ValueError('返回内容不是支持的台标图片（支持 PNG、JPEG、GIF、WebP、ICO、BMP、静态 SVG）。')


def validate_url(url):
    try:
        parts = urlsplit(url)
        if len(url) > 4096 or parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password:
            raise ValueError
        if parts.port is not None and not 1 <= parts.port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError('台标地址必须是有效的 http(s) 地址，且不能包含账号密码。') from None
    return url


def address(base, name):
    result = base + '/logo/' + url_path(name)
    if len(result) > 400:
        raise ValueError('服务器地址过长，生成的台标地址超过频道字段上限。')
    return result


def url_path(name):
    """Quote URL-reserved ASCII while keeping readable Chinese file names."""
    encoded = quote(name)
    def decode_unicode(match):
        try:
            return bytes.fromhex(match.group(0).replace('%', '')).decode('utf-8')
        except (ValueError, UnicodeDecodeError):
            return match.group(0)
    return NON_ASCII_ESCAPED.sub(decode_unicode, encoded)


def readable_url(url):
    """Return a local logo URL with Chinese file names decoded for display."""
    if not url:
        return ''
    parts = urlsplit(url)
    if not parts.path.startswith('/logo/'):
        return url
    name = unquote(parts.path.removeprefix('/logo/'))
    if not LOCAL_NAME.fullmatch(name):
        return url
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != 'v'
    ]
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        '/logo/' + url_path(name),
        urlencode(query),
        parts.fragment,
    ))


def display_url(url):
    """Readable local logo URL; remote URLs omit query and credentials."""
    readable = readable_url((url or '').strip())
    if not readable:
        return ''
    parts = urlsplit(readable)
    if not parts.scheme or parts.path.startswith('/logo/'):
        return readable
    host = parts.hostname or ''
    if parts.port:
        host += f':{parts.port}'
    return urlunsplit((parts.scheme, host, parts.path, '', ''))


def store(url, base, channel_name='', channel_pk=None):
    url = (url or '').strip()
    if url.startswith('//'):
        url = 'https:' + url
    name = local_name(url)
    if name:
        target = directory() / name
        if target.is_file() and not target.is_symlink():
            if channel_name:
                if target.stat().st_size > MAX_BYTES:
                    raise ValueError('本地台标超过 5 MiB，请选择较小的图片。')
                body, extension = image_data(target.read_bytes())
                return write_image(body, extension, base, channel_name, channel_pk), False
            return address(base, name), False
        if url.startswith('/') or urlsplit(url).netloc == urlsplit(base).netloc:
            raise ValueError('本地台标文件不存在，请先选择有效的原始台标地址。')
    validate_url(url)
    deadline = time.monotonic() + 20
    from crawl.proxy_transport import without_source_proxy
    from .url_policy import validate_fetch_url
    try:
        with without_source_proxy(), requests.Session() as session:
            session.trust_env = False
            for _ in range(6):
                validate_url(url)
                validate_fetch_url(url)
                with session.get(url, stream=True, timeout=(4, 5), allow_redirects=False,
                                 headers={'User-Agent':'EPG-Console/Logo','Accept':'image/*'}) as response:
                    if response.status_code in (301,302,303,307,308):
                        url = urljoin(url, response.headers.get('Location',''))
                        if time.monotonic() > deadline:
                            raise ValueError('下载台标超时。')
                        continue
                    if response.status_code != 200:
                        raise ValueError(f'台标下载失败：HTTP {response.status_code}。')
                    chunks = bytearray()
                    for chunk in response.iter_content(16384):
                        chunks.extend(chunk)
                        if len(chunks) > MAX_BYTES:
                            raise ValueError('台标超过 5 MiB，未转存。')
                        if time.monotonic() > deadline:
                            raise ValueError('下载台标超时。')
                    body, extension = image_data(bytes(chunks))
                    break
            else:
                raise ValueError('台标重定向次数过多。')
    except requests.exceptions.Timeout:
        raise ValueError('下载台标超时，原地址保留。') from None
    except requests.exceptions.SSLError:
        raise ValueError('台标站点 TLS 证书或握手失败。') from None
    except requests.exceptions.RequestException:
        raise ValueError('台标下载网络失败，请检查地址、DNS 和网络连通性。') from None
    return write_image(body, extension, base, channel_name, channel_pk), True


def upload(file, base, channel_name='', channel_pk=None):
    if file.size > MAX_BYTES:
        raise ValueError('台标超过 5 MiB，未上传。')
    body = bytearray()
    for chunk in file.chunks():
        body.extend(chunk)
        if len(body) > MAX_BYTES:
            raise ValueError('台标超过 5 MiB，未上传。')
    clean, extension = image_data(bytes(body))
    return write_image(clean, extension, base, channel_name, channel_pk)


def write_image(body, extension, base, channel_name='', channel_pk=None):
    digest = hashlib.sha256(body).hexdigest()
    if channel_name:
        from .models import Channel
        original = str(channel_name).strip()
        stem = re.sub(r'[/\\<>:"|?*\x00-\x1f]', '_', original).strip('. ')[:32] or 'channel'
        duplicate = Channel.objects.filter(name__iexact=original)
        if channel_pk:
            duplicate = duplicate.exclude(pk=channel_pk)
        if stem != original or duplicate.exists():
            suffix = str(channel_pk) if channel_pk else hashlib.sha256(original.encode()).hexdigest()[:8]
            stem += '-' + suffix
        name = stem + '.' + extension
    else:
        name = digest + '.' + extension
    result = address(base, name)
    if len(result)>400:
        raise ValueError('服务器地址或频道名过长，台标地址超过 400 字符。')
    root = directory()
    with tempfile.NamedTemporaryFile(dir=root, prefix='.logo-', delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.chmod(0o644)
        with file_lock():
            os.replace(temp, root / name)
    finally:
        temp.unlink(missing_ok=True)
    return result


def serve(request, name):
    if name.startswith('.') or not LOCAL_NAME.fullmatch(name):
        raise Http404
    target = directory() / name
    if target.is_symlink() or not target.is_file():
        raise Http404
    try:
        stream = target.open('rb')
    except OSError:
        raise Http404 from None
    stat = os.fstat(stream.fileno())
    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
    last_modified = http_date(stat.st_mtime)
    cache_control = 'public, max-age=86400, stale-while-revalidate=604800'

    def decorate(response):
        response['Cache-Control'] = cache_control
        response['ETag'] = etag
        response['Last-Modified'] = last_modified
        response['X-Content-Type-Options'] = 'nosniff'
        response['X-Frame-Options'] = 'DENY'
        response['Referrer-Policy'] = 'same-origin'
        response['Cross-Origin-Opener-Policy'] = 'same-origin'
        response['Content-Security-Policy'] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        return response

    not_modified = False
    if_none_match = request.headers.get('If-None-Match', '').strip()
    if if_none_match:
        tags = [item.strip() for item in if_none_match.split(',')]
        not_modified = '*' in tags or any(
            item.removeprefix('W/') == etag for item in tags
        )
    else:
        since = parse_http_date_safe(request.headers.get('If-Modified-Since', ''))
        if since is not None:
            not_modified = int(stat.st_mtime) <= since
    if not_modified:
        stream.close()
        return decorate(HttpResponseNotModified())
    return decorate(FileResponse(
        stream, content_type=TYPES[name.rsplit('.', 1)[1]]
    ))


def run(task):
    from .models import Channel, LogoMapping, Task
    from .tasks import enqueue
    user = task.requested_by
    if not user or not user.is_active or not user.is_staff or not user.has_perm('web.change_channel'):
        raise PermissionError('台标转存需要有效管理员及频道修改权限。')
    channel_ids = task.params.get('channel_ids') or []
    mapping_ids = task.params.get('mapping_ids') or []
    default_logo = (task.params.get('default_logo') or '').strip()
    total = len(channel_ids) + len(mapping_ids) + (1 if default_logo else 0)
    results = []
    cached = {}
    done = skipped = failed = 0
    channel_done = mapping_done = default_done = 0
    for pk in channel_ids:
        if Task.objects.filter(pk=task.pk, cancel_requested=True).exists():
            break
        row = Channel.objects.filter(pk=pk).first()
        if row is None:
            skipped += 1
        elif not (row.logo or '').strip():
            skipped += 1
        else:
            try:
                if row.logo not in cached:
                    cached[row.logo] = store(row.logo, task.params['base'], row.name, row.pk)
                    url, downloaded = cached[row.logo]
                else:
                    url, _ = cached[row.logo]
                    url, downloaded = store(url, task.params['base'], row.name, row.pk)
                from .change_history import bulk_change
                current = Channel.objects.filter(pk=pk, logo=row.logo)
                changed = bulk_change(current, ['logo'], lambda: current.update(logo=url))
                if changed:
                    done += 1
                    channel_done += 1
                else:
                    skipped += 1
                results.append({'source':row.name,'status':'success' if changed else 'skipped',
                                'message':('已转存' if downloaded else '已在本地') if changed else '频道台标已被修改，保留新值'})
            except (ValueError, OSError) as exc:
                # Network URLs can contain private tokens; never log their values.
                message = str(exc) if isinstance(exc, ValueError) else '本地台标文件无法写入，请检查 data/logo 权限或磁盘空间。'
                failed += 1
                results.append({'source':row.name,'status':'failed','error':message})
        Task.objects.filter(pk=task.pk).update(
            summary=f'已处理 {done+skipped+failed}/{total}；成功 {done}，跳过 {skipped}，失败 {failed}。',
            details=results[-200:])
    for pk in mapping_ids:
        if Task.objects.filter(pk=task.pk, cancel_requested=True).exists():
            break
        mapping = LogoMapping.objects.filter(pk=pk).first()
        if mapping is None or not (mapping.logo_url or '').strip():
            skipped += 1
        else:
            old_url = mapping.logo_url
            try:
                url, downloaded = store(
                    old_url,
                    task.params['base'],
                    mapping.channel_name,
                )
                changed = LogoMapping.objects.filter(
                    pk=mapping.pk, logo_url=old_url
                ).update(logo_url=url)
                if changed:
                    from .logo_cache import clear_logo_mapping_cache
                    clear_logo_mapping_cache()
                    done += 1
                    mapping_done += 1
                    results.append({
                        'source': '台标映射：' + mapping.channel_name,
                        'status': 'success',
                        'message': '已转存' if downloaded else '已在本地',
                    })
                else:
                    skipped += 1
                    results.append({
                        'source': '台标映射：' + mapping.channel_name,
                        'status': 'skipped',
                        'message': '映射地址已被修改，保留新值',
                    })
            except (ValueError, OSError) as exc:
                message = str(exc) if isinstance(exc, ValueError) else '本地台标文件无法写入。'
                failed += 1
                results.append({
                    'source': '台标映射：' + mapping.channel_name,
                    'status': 'failed',
                    'error': message,
                })
        Task.objects.filter(pk=task.pk).update(
            summary=f'已处理 {done+skipped+failed}/{total}；成功 {done}，跳过 {skipped}，失败 {failed}。',
            details=results[-200:])
    if default_logo:
        if Task.objects.filter(pk=task.pk, cancel_requested=True).exists():
            pass
        else:
            try:
                from .runtime_config import get_config
                config = get_config()
                if (config.options or {}).get('diyp_default_logo', '').strip() != default_logo:
                    skipped += 1
                    results.append({
                        'source': '默认台标', 'status': 'skipped',
                        'message': '默认台标已被修改，保留新值',
                    })
                else:
                    url, downloaded = store(
                        default_logo,
                        task.params['base'],
                        '默认台标',
                    )
                    config.refresh_from_db()
                    if (config.options or {}).get('diyp_default_logo', '').strip() != default_logo:
                        skipped += 1
                        results.append({
                            'source': '默认台标', 'status': 'skipped',
                            'message': '默认台标已被修改，保留新值',
                        })
                    else:
                        config.options = {
                            **(config.options or {}),
                            'diyp_default_logo': url,
                        }
                        config.save(update_fields=['options'])
                        done += 1
                        default_done += 1
                        results.append({
                            'source': '默认台标', 'status': 'success',
                            'message': '已转存' if downloaded else '已在本地',
                        })
            except (ValueError, OSError) as exc:
                message = str(exc) if isinstance(exc, ValueError) else '本地台标文件无法写入。'
                failed += 1
                results.append({
                    'source': '默认台标', 'status': 'failed',
                    'error': message,
                })
            Task.objects.filter(pk=task.pk).update(
                summary=f'已处理 {done+skipped+failed}/{total}；成功 {done}，跳过 {skipped}，失败 {failed}。',
                details=results[-200:])
    if channel_done:
        enqueue('xml', user=user, params={'after_logo':task.pk})
    cancelled = Task.objects.filter(pk=task.pk, cancel_requested=True).exists()
    Task.objects.filter(pk=task.pk).update(
        status='cancelled' if cancelled else ('partial' if failed and done else 'failed' if failed else 'success'),
        summary=(
            f'台标转存：成功 {done}（频道 {channel_done}，映射 {mapping_done}'
            + (f'，默认台标 {default_done}' if default_done else '')
            + f'），'
            f'跳过 {skipped}，失败 {failed}；失败项保留原地址。'
            + ('XML 更新已排队。' if channel_done else '')
        ),
        details=results[-200:])
