"""Download XMLTV snapshots and build an immutable, indexed local programme cache."""
import base64
from contextlib import closing
import datetime
import fcntl
from functools import lru_cache
import gzip
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
from types import MappingProxyType
import uuid
import zlib
from defusedxml import ElementTree as ET
from urllib.parse import urljoin
import requests
from django.core.exceptions import ValidationError
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from .catalog import (
    fuzzy_key_match,
    generic_channel_conflict,
    name_key,
)
from .catalog_identifiers import searchable_identifier
from .models import Channel_list, XmltvFeed

MAX_DOWNLOAD = 100 * 1024 * 1024
MAX_XML = 512 * 1024 * 1024
DEFAULT_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/120.0.0.0 Safari/537.36'
)


def identifier(feed_id, channel_id):
    encoded = base64.urlsafe_b64encode(channel_id.encode()).decode().rstrip('=')
    value = f'{feed_id}:{encoded}'
    if len(value) > 285:
        raise ValueError('XMLTV 频道 ID 过长。')
    return value


def split_identifier(value):
    feed_id, encoded = value.split(':', 1)
    return int(feed_id), base64.b64decode(encoded + '=' * (-len(encoded) % 4), altchars=b'-_', validate=True).decode()


def directory():
    path = Path(settings.DATA_DIR) / 'xmltv'
    path.mkdir(parents=True, exist_ok=True)
    return path


def parse_time(value):
    match = re.fullmatch(r'(\d{12}|\d{14})(?:\s*(Z|[+-]\d{4}))?', (value or '').strip())
    if not match:
        raise ValueError('无效 XMLTV 节目时间。')
    digits, offset = match.groups()
    dt = datetime.datetime.strptime(digits, '%Y%m%d%H%M%S' if len(digits) == 14 else '%Y%m%d%H%M')
    offset = '+0800' if not offset else ('+0000' if offset == 'Z' else offset)
    return dt.replace(tzinfo=datetime.datetime.strptime(offset, '%z').tzinfo).astimezone(timezone.get_current_timezone())


class DownloadAttemptsFailed(requests.ConnectionError):
    """Only contains numbered attempts and sanitized reasons, never request URLs."""


class InvalidCandidate(ValueError):
    pass


def download(url, destination, *, accelerators='', validate=None, user_agent=''):
    from crawl.source_env import scope
    from crawl.proxy_transport import only_proxy,failure_reason
    from urllib.parse import urlsplit

    def candidates(feed_url, configured):
        result = [feed_url]
        source = urlsplit(feed_url)
        for line in (configured or '').splitlines():
            value = line.strip()
            if not value:
                continue
            # A trailing-slash host is accepted as a prefix for raw GitHub files.
            prefix = urlsplit(value)
            if prefix.path in ('', '/') and not prefix.query and source.hostname == 'raw.githubusercontent.com':
                value = value.rstrip('/') + '/' + feed_url
            if value not in result:
                result.append(value)
        return result

    with scope('xmltv') as snapshot:
        from .options import options
        opts = options()
        urls = candidates(url, accelerators)
        proxies = snapshot['proxies']
        paths = len(urls) * max(1, len(proxies))
        passes = max(1, min(3, int(opts.get('retries', 3))))
        if paths > 2:
            passes = 1
        delay = max(0, min(5, float(opts.get('retry_delay_seconds', 1))))
        if passes == 1 and paths == 1 and validate is None:
            return _download(url, destination, user_agent=user_agent)
        errors = []
        for pass_index in range(passes):
            for url_index, candidate in enumerate(urls):
                proxy_attempts = range(len(proxies)) if proxies else (None,)
                for proxy_index in proxy_attempts:
                    try:
                        fetch_options = {'require_https': True} if url_index > 0 else {}
                        if proxy_index is None:
                            _download(
                                candidate,
                                destination,
                                user_agent=user_agent,
                                **fetch_options,
                            )
                        else:
                            with only_proxy(proxy_index):
                                _download(
                                    candidate,
                                    destination,
                                    user_agent=user_agent,
                                    **fetch_options,
                                )
                        if validate:
                            validate()
                        return
                    except (requests.RequestException, InvalidCandidate) as exc:
                        label = '原始地址' if url_index == 0 else f'加速地址 {url_index}'
                        if proxy_index is not None:
                            label += f'、代理 {proxy_index+1}'
                        if pass_index:
                            label += f'、第 {pass_index+1} 轮'
                        reason = str(exc) if isinstance(exc, InvalidCandidate) else failure_reason(exc)
                        errors.append(f'{label}：{reason}')
            if pass_index + 1 < passes and delay:
                time.sleep(delay)
        shown = errors if len(errors) <= 4 else errors[:1] + ['…'] + errors[-3:]
        raise DownloadAttemptsFailed(f'共 {len(errors)} 次尝试均失败（'+'；'.join(shown)+'）')


def _download(url, destination, *, user_agent='', require_https=False):
    from .runtime_config import get_config
    from .options import options
    from .url_policy import validate_fetch_url
    config=get_config(); opts=options(config)
    limit=config.options.get('xmltv_download_mib',MAX_DOWNLOAD//1024//1024)*1024*1024
    deadline = time.monotonic() + opts['xmltv_download_seconds']
    session = requests.Session()
    session.max_redirects = 5
    user_agent = (user_agent or '').strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in user_agent):
        raise ValueError('User-Agent 不能包含换行或控制字符。')
    session.headers['User-Agent'] = user_agent or DEFAULT_USER_AGENT
    with session:
        current = url
        for _ in range(6):
            validate_fetch_url(current, https_only=require_https)
            with session.get(
                current,
                stream=True,
                allow_redirects=False,
                timeout=(opts['xmltv_connect_seconds'],opts['xmltv_read_seconds']),
            ) as response:
                if response.status_code in (301,302,303,307,308):
                    location = response.headers.get('Location', '').strip()
                    if not location:
                        response.raise_for_status()
                    current = urljoin(current, location)
                    continue
                response.raise_for_status()
                total = 0
                with open(destination, 'wb') as output:
                    for chunk in response.iter_content(65536):
                        total += len(chunk)
                        if total > limit or time.monotonic() > deadline:
                            raise ValueError('XMLTV 下载超过大小或时间限制。')
                        output.write(chunk)
                return
        raise ValueError('XMLTV 下载重定向次数过多。')


def expand(source, destination):
    from .runtime_config import get_config
    config=get_config()
    limit=config.options['xmltv_expanded_mib']*1024*1024 if 'xmltv_expanded_mib' in config.options else MAX_XML
    with open(source, 'rb') as stream:
        compressed = stream.read(2) == b'\x1f\x8b'
    opener = gzip.open if compressed else open
    with opener(source, 'rb') as stream, open(destination, 'wb') as output:
        total, tail = 0, b''
        while chunk := stream.read(65536):
            total += len(chunk)
            checked = (tail + chunk).upper()
            if total > limit:
                raise ValueError(f'XMLTV 解压后超过设置的 {limit//1024//1024} MiB。')
            if b'<!ENTITY' in checked or b'\x00' in chunk:
                raise ValueError('XMLTV 不支持实体声明或 UTF-16/32 编码，请使用 UTF-8 XML。')
            tail = checked[-16:]
            output.write(chunk)
    # XMLTV commonly declares an external xmltv.dtd. Ignore a standalone
    # declaration in the prolog; never fetch a DTD or allow an internal subset.
    quoted = rb'''(?:"[^"<>\[\]]{1,2048}"|'[^'<>\[\]]{1,2048}')'''
    pattern = rb'<!DOCTYPE\s+tv(?:\s+SYSTEM\s+' + quoted + rb'|\s+PUBLIC\s+' + quoted + rb'\s+' + quoted + rb')?\s*>'
    with open(destination, 'r+b') as output:
        prefix = output.read(65536)
        match = re.search(pattern, prefix)
        root_at = prefix.find(b'<tv')
        if match and (root_at == -1 or match.end() <= root_at):
            output.seek(match.start())
            output.write(b' ' * len(match.group()))
        output.seek(0)
        tail = b''
        while chunk := output.read(65536):
            if b'<!DOCTYPE' in (tail + chunk).upper():
                raise ValueError('不支持带内部子集、重复或位置异常的 DTD 声明；标准外部 XMLTV 声明可用。')
            tail = chunk[-16:]


def failure_message(exc, phase):
    if isinstance(exc, DownloadAttemptsFailed):
        reason = str(exc)[:240]
    elif isinstance(exc, requests.HTTPError):
        code = exc.response.status_code if exc.response is not None else '未知'
        reason = f'服务器返回 HTTP {code}'
    elif isinstance(exc, requests.Timeout):
        reason = '连接或读取超时'
    elif isinstance(exc, requests.RequestException):
        reason = f'网络请求失败（{type(exc).__name__}），请检查 DNS、网络或证书'
    elif isinstance(exc, ET.ParseError):
        reason = f'XML 格式错误（第 {exc.position[0]} 行，第 {exc.position[1]} 列）'
    elif isinstance(exc, (gzip.BadGzipFile, EOFError)):
        reason = 'gzip 文件不完整或压缩格式无效'
    elif isinstance(exc, PermissionError):
        reason = '本地 data/xmltv 文件读写或替换权限不足'
    elif isinstance(exc, ValidationError):
        reason = '来源配置未通过校验，请检查名称和 HTTP(S) 地址'
    elif isinstance(exc, (ValueError, RuntimeError)):
        reason = re.sub(r'https?://\S+', '[地址已隐藏]', str(exc))[:180]
    elif isinstance(exc, OSError):
        reason = f'本地文件操作失败（错误码 {exc.errno}）'
    else:
        reason = f'处理异常（{type(exc).__name__}）'
    return f'{phase}：{reason}；已保留原有数据。'[:300]


def build_index(xml_file, database, feed_id):
    from .options import options
    limit=options()['xmltv_max_programmes']
    count = skipped = 0
    with closing(sqlite3.connect(database)) as db:
        db.executescript(
            'CREATE TABLE channels (id TEXT PRIMARY KEY, name TEXT, logo TEXT, category TEXT);'
            'CREATE TABLE channel_names (channel TEXT, name TEXT, normalized TEXT);'
            'CREATE TABLE programmes (channel TEXT, date TEXT, start TEXT, stop TEXT, title TEXT, description TEXT);'
        )
        root = None
        for event, element in ET.iterparse(xml_file, events=('start', 'end')):
            if root is None:
                root = element
                if element.tag != 'tv':
                    raise ValueError('文件不是 XMLTV（根节点必须为 tv）。')
            if event != 'end' or element.tag not in ('channel', 'programme'):
                continue
            if element.tag == 'channel':
                key = (element.get('id') or '').strip()
                display_names = []
                for node in element.findall('display-name'):
                    value = (node.text or '').strip()
                    if value and value not in display_names:
                        display_names.append(value)
                name = display_names[0] if display_names else key
                if not key or not name or len(name) > 160:
                    raise ValueError('XMLTV 频道名称或 ID 无效。')
                identifier(feed_id, key)
                icon = element.find('icon')
                db.execute('INSERT OR REPLACE INTO channels VALUES (?,?,?,?)',
                    (key, name, (icon.get('src', '') if icon is not None else '')[:500], (element.findtext('category') or '其他')[:100]))
                for alias in display_names or [name]:
                    alias = alias[:160]
                    normalized = name_key(alias)
                    if normalized:
                        db.execute(
                            'INSERT INTO channel_names VALUES (?,?,?)',
                            (key, alias, normalized),
                        )
            else:
                try:
                    start = parse_time(element.get('start'))
                    end = parse_time(element.get('stop')) if element.get('stop') else None
                    title = (element.findtext('title') or '').strip()
                    if not element.get('channel') or not title or (end and end <= start):
                        raise ValueError
                    db.execute('INSERT INTO programmes VALUES (?,?,?,?,?,?)', (element.get('channel'),
                        start.date().isoformat(), start.isoformat(), end.isoformat() if end else None,
                        title[:200], (element.findtext('desc') or '')[:20000]))
                    count += 1
                    if count > limit:
                        raise RuntimeError(f'XMLTV 超过设置的 {limit} 条节目限制。')
                except (ValueError, OverflowError):
                    skipped += 1
            element.clear()
            root.clear()
        channel_count = db.execute('SELECT COUNT(*) FROM channels').fetchone()[0]
        matched = db.execute('SELECT COUNT(*) FROM programmes p JOIN channels c ON c.id=p.channel').fetchone()[0]
        if not channel_count or not matched:
            raise ValueError('XMLTV 没有有效频道与对应节目，保留原快照。')
        db.executescript(
            'CREATE INDEX programme_channel_date ON programmes(channel,date,start);'
            'CREATE INDEX channel_names_lookup ON channel_names(normalized,channel);'
        )
        db.commit()
    return channel_count, count, skipped


def history_path(feed_id):
    return directory() / f'{int(feed_id)}-history.sqlite3'


def remove_history(feed_id):
    if not feed_id:
        return
    try:
        history_path(feed_id).unlink(missing_ok=True)
    except OSError:
        pass


def _prepare_history(destination, existing, url):
    destination.unlink(missing_ok=True)
    seed = False
    if existing.is_file():
        try:
            with _sqlite_readonly(existing) as source, closing(
                sqlite3.connect(destination)
            ) as target:
                source.backup(target)
                target.execute('PRAGMA journal_mode=DELETE')
                target.commit()
            with _sqlite_readonly(destination) as db:
                row = db.execute(
                    "SELECT value FROM meta WHERE key='url'"
                ).fetchone()
            seed = bool(row and row[0] == url)
        except sqlite3.Error:
            destination.unlink(missing_ok=True)
            seed = False
    if not seed:
        destination.unlink(missing_ok=True)
    with closing(sqlite3.connect(destination)) as db:
        db.executescript(
            'CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);'
            'CREATE TABLE IF NOT EXISTS channels '
            '(id TEXT PRIMARY KEY, name TEXT, logo TEXT, category TEXT);'
            'CREATE TABLE IF NOT EXISTS channel_names '
            '(channel TEXT, name TEXT, normalized TEXT);'
            'CREATE TABLE IF NOT EXISTS programmes '
            '(channel TEXT, date TEXT, start TEXT, stop TEXT, title TEXT, description TEXT);'
            'CREATE UNIQUE INDEX IF NOT EXISTS channel_names_unique '
            'ON channel_names(channel,name);'
            'CREATE INDEX IF NOT EXISTS channel_names_lookup '
            'ON channel_names(normalized,channel);'
            'CREATE INDEX IF NOT EXISTS programme_channel_date '
            'ON programmes(channel,date,start);'
            'CREATE INDEX IF NOT EXISTS programme_date ON programmes(date);'
        )
        db.commit()
    return seed


def build_history(feed_id, url, incoming_database, retain_days, destination):
    """Merge a downloaded XMLTV index into a per-source daily retention cache."""
    incoming = Path(incoming_database).resolve()
    destination = Path(destination)
    _prepare_history(destination, history_path(feed_id), url)
    retain_days = max(1, min(365, int(retain_days)))
    today = timezone.localdate()
    cutoff = (
        today - datetime.timedelta(days=retain_days - 1)
    ).isoformat()
    today_text = today.isoformat()
    with closing(sqlite3.connect(destination)) as db:
        db.execute('PRAGMA foreign_keys=OFF')
        db.execute('ATTACH DATABASE ? AS incoming', (str(incoming),))
        try:
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM incoming.sqlite_master WHERE type='table'"
                )
            }
            with db:
                db.execute(
                    'INSERT OR REPLACE INTO main.channels '
                    'SELECT id,name,logo,category FROM incoming.channels'
                )
                db.execute(
                    'DELETE FROM main.channel_names WHERE channel IN '
                    '(SELECT id FROM incoming.channels)'
                )
                if 'channel_names' in tables:
                    db.execute(
                        'INSERT OR IGNORE INTO main.channel_names '
                        'SELECT channel,name,normalized FROM incoming.channel_names'
                    )
                else:
                    db.executemany(
                        'INSERT OR IGNORE INTO main.channel_names VALUES (?,?,?)',
                        [
                            (channel_id, name, name_key(name))
                            for channel_id, name in db.execute(
                                'SELECT id,name FROM incoming.channels'
                            )
                        ],
                    )
                db.execute(
                    'CREATE TEMP TABLE incoming_programme_days '
                    '(channel TEXT, date TEXT, PRIMARY KEY(channel,date))'
                )
                db.execute(
                    'INSERT OR IGNORE INTO incoming_programme_days '
                    'SELECT DISTINCT channel,date FROM incoming.programmes'
                )
                # The newest snapshot is authoritative for today and every
                # future date. Past dates remain cumulative within retention.
                db.execute(
                    'DELETE FROM main.programmes WHERE date>=?',
                    (today_text,),
                )
                db.execute(
                    'DELETE FROM main.programmes WHERE EXISTS ('
                    'SELECT 1 FROM incoming_programme_days AS source '
                    'WHERE source.channel=main.programmes.channel '
                    'AND source.date=main.programmes.date '
                    'AND source.date<?)',
                    (today_text,),
                )
                db.execute(
                    'INSERT INTO main.programmes '
                    '(channel,date,start,stop,title,description) '
                    'SELECT channel,date,start,stop,title,description '
                    'FROM incoming.programmes WHERE date>=?',
                    (cutoff,),
                )
                db.execute(
                    'DELETE FROM main.programmes WHERE date<?', (cutoff,)
                )
                db.execute(
                    'DELETE FROM main.channel_names WHERE channel NOT IN '
                    '(SELECT DISTINCT channel FROM main.programmes)'
                )
                db.execute(
                    'DELETE FROM main.channels WHERE id NOT IN '
                    '(SELECT DISTINCT channel FROM main.programmes)'
                )
                db.executemany(
                    'INSERT OR REPLACE INTO main.meta(key,value) VALUES (?,?)',
                    [
                        ('url', url),
                        ('retain_days', str(retain_days)),
                        ('updated_at', timezone.now().isoformat()),
                    ],
                )
        finally:
            db.execute('DETACH DATABASE incoming')
            db.commit()


def refresh_feed(pk):
    started=time.monotonic()
    from .observability import observe
    from .options import options
    opts=options()
    retain_days=opts['xmltv_retain_days']
    root = directory()
    with open(root / f'{pk}.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        feed = XmltvFeed.objects.get(pk=pk, enabled=True)
        for abandoned in root.glob(f'{pk}-staging-*'):
            if abandoned.is_dir():
                shutil.rmtree(abandoned, ignore_errors=True)
        phase = '检查配置'
        try:
            feed.full_clean()
            with tempfile.TemporaryDirectory(prefix=f'{pk}-staging-', dir=root) as staging:
                work = Path(staging)
                phase = '下载文件'
                indexed = []
                def validate_candidate():
                    (work / 'index.sqlite3').unlink(missing_ok=True)
                    try:
                        expand(work / 'source.download', work / 'source.xml')
                        indexed[:] = build_index(work / 'source.xml', work / 'index.sqlite3', pk)
                    except (ET.ParseError, gzip.BadGzipFile, EOFError, zlib.error):
                        raise InvalidCandidate('响应不是完整有效的 XML / gzip 文件') from None
                    except ValueError as exc:
                        if '没有有效频道' in str(exc):
                            raise InvalidCandidate('响应没有有效频道与节目') from None
                        if '根节点必须为 tv' in str(exc):
                            raise InvalidCandidate('响应的 XML 根节点不是 tv') from None
                        if '频道名称或 ID 无效' in str(exc) or '频道 ID 过长' in str(exc):
                            raise InvalidCandidate('响应包含无效的 XMLTV 频道名称或 ID') from None
                        raise
                download(feed.url, work / 'source.download',
                         accelerators=feed.github_accelerators if feed.github_acceleration_enabled else '',
                         user_agent=feed.user_agent,
                         validate=validate_candidate)
                channels, programmes, skipped = indexed
                os.remove(work / 'source.download')
                phase = '合并 XMLTV 保留数据'
                build_history(
                    pk,
                    feed.url,
                    work / 'index.sqlite3',
                    retain_days,
                    work / 'history.sqlite3',
                )
                generation = f'{pk}-{uuid.uuid4().hex}'
                target = root / generation
                phase = '发布本地快照'
                os.replace(work, target)
                try:
                    phase = '同步频道目录'
                    with closing(sqlite3.connect(target / 'index.sqlite3')) as db, transaction.atomic():
                        current = XmltvFeed.objects.select_for_update().get(pk=pk)
                        if (current.url != feed.url or current.user_agent != feed.user_agent
                                or current.github_accelerators != feed.github_accelerators
                                or current.github_acceleration_enabled != feed.github_acceleration_enabled or not current.enabled):
                            raise ValueError('来源配置已变更，请重新更新。')
                        existing = {
                            row.out_channel_id: row
                            for row in Channel_list.objects.select_for_update().filter(
                                source='xmltv', out_channel_id__startswith=f'{pk}:'
                            )
                        }
                        from .catalog_changes import record_refresh, previous_rows
                        previous = previous_rows(existing)
                        current_rows = {}
                        create_rows, update_rows, seen = [], [], set()
                        for channel_id, name, logo, category in db.execute('SELECT * FROM channels'):
                            key = identifier(pk, channel_id)
                            seen.add(key)
                            values = {
                                'out_name': name,
                                'normalized_name': name_key(name),
                                'logo': logo,
                                'category': category,
                                'is_alive': True,
                                'update_date': timezone.localdate(),
                                'search_identifier': searchable_identifier('xmltv', key),
                            }
                            current_rows[key] = values
                            row = existing.get(key)
                            if row is None:
                                create_rows.append(Channel_list(
                                    source='xmltv', out_channel_id=key, **values
                                ))
                            else:
                                for field, value in values.items():
                                    setattr(row, field, value)
                                update_rows.append(row)
                        record_refresh('xmltv', previous, current_rows)
                        Channel_list.objects.filter(
                            pk__in=[row.pk for key, row in existing.items() if key not in seen]
                        ).update(is_alive=False)
                        Channel_list.objects.bulk_create(create_rows, batch_size=500)
                        Channel_list.objects.bulk_update(
                            update_rows,
                            ('out_name', 'normalized_name', 'logo', 'category',
                             'is_alive', 'update_date', 'search_identifier'),
                            batch_size=500,
                        )
                        current.snapshot = generation
                        current.last_updated = timezone.now()
                        current.last_error = ''
                        current.channel_count, current.programme_count = channels, programmes
                        current.save(update_fields=['snapshot','last_updated','last_error','channel_count','programme_count'])
                        os.replace(
                            target / 'history.sqlite3',
                            history_path(pk),
                        )
                except Exception:
                    shutil.rmtree(target)
                    raise
            # Keep the latest two generations; allow in-flight readers an hour to finish.
            old = sorted((p for p in root.glob(f'{pk}-*') if p.is_dir() and '-staging-' not in p.name), key=lambda p:p.stat().st_mtime, reverse=True)
            for path in old[opts['xmltv_snapshot_keep']:]:
                if path.stat().st_mtime < time.time() - opts['xmltv_snapshot_grace_seconds']:
                    shutil.rmtree(path, ignore_errors=True)
            observe(f'xmltv:{pk}','xmltv',True,f'更新 {channels} 个频道、{programmes} 条节目。',elapsed=time.monotonic()-started,context=feed.name)
            return {'feed_id': pk, 'name': feed.name, 'channels': channels, 'programmes': programmes, 'skipped': skipped, 'status': 'success'}
        except Exception as exc:
            message = failure_message(exc, phase)
            XmltvFeed.objects.filter(pk=pk).update(last_error=message)
            observe(f'xmltv:{pk}','xmltv',False,message,elapsed=time.monotonic()-started,error=exc,context=feed.name)
            raise ValueError(message) from None


def source_name(value):
    try:
        pk, _ = split_identifier(value)
        return 'XMLTV · ' + XmltvFeed.objects.get(pk=pk).name
    except (ValueError, XmltvFeed.DoesNotExist):
        return 'XMLTV 文件'


def _snapshot_database(feed):
    if not re.fullmatch(rf'{feed.pk}-[a-f0-9]{{32}}', feed.snapshot):
        raise ValueError('请先更新 XMLTV 来源。')
    root = directory().resolve()
    database = (root / feed.snapshot / 'index.sqlite3').resolve()
    if root not in database.parents or not database.is_file():
        raise ValueError('XMLTV 本地快照不存在，请先更新来源。')
    return database


def _sqlite_readonly(database):
    return closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True))


@lru_cache(maxsize=128)
def _snapshot_channel_index(index_file, stamp):
    del stamp
    database = Path(index_file)
    values = {}
    with _sqlite_readonly(database) as db:
        tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        primary = {
            str(channel_id): (str(name), str(logo or ''))
            for channel_id, name, logo in db.execute(
                'SELECT id,name,logo FROM channels'
            )
        }
        alias_rows = []
        if 'channel_names' in tables:
            alias_rows = list(db.execute(
                'SELECT channel,name FROM channel_names ORDER BY channel,name'
            ))
        for channel_id, (name, logo) in primary.items():
            values.setdefault(name_key(name), []).append(
                (channel_id, name, name, logo)
            )
        for channel_id, alias in alias_rows:
            item = primary.get(str(channel_id))
            if item is None:
                continue
            name, logo = item
            key = name_key(alias)
            if not key:
                continue
            entry = (str(channel_id), name, str(alias), logo)
            bucket = values.setdefault(key, [])
            if entry not in bucket:
                bucket.append(entry)
    return MappingProxyType({
        key: tuple(bucket)
        for key, bucket in values.items()
    })


def _fallback_records(db, channel_id, day):
    dates = [
        (day + datetime.timedelta(days=offset)).isoformat()
        for offset in (-1, 0, 1)
    ]
    rows = list(db.execute(
        'SELECT start,stop,title,description FROM programmes '
        'WHERE channel=? AND date IN (?,?,?) ORDER BY start',
        (channel_id, *dates),
    ))
    records = []
    for start, stop, title, description in rows:
        try:
            start_at = datetime.datetime.fromisoformat(start)
            end_at = datetime.datetime.fromisoformat(stop) if stop else None
        except (TypeError, ValueError):
            continue
        records.append({
            'channel_id': 'xmltv-fallback',
            'starttime': start_at,
            'endtime': end_at,
            'title': title,
            'descr': description or '',
            'program_date': start_at.date(),
            'source': 'xmltv',
        })
    return records


def _fallback_candidate(
    database, feed, entry, day, config, opts, midnight, next_midnight
):
    channel_id, display_name, _alias, logo = entry
    with _sqlite_readonly(database) as db:
        records = _fallback_records(db, channel_id, day)
    if not records:
        return None
    from .programmes import format_day, prepare
    prepared = prepare(records)
    covers_day = any(
        row['starttime'] < next_midnight
        and (
            row.get('endtime') is None
            or row['endtime'] > midnight
        )
        for row in prepared
    )
    if not covers_day:
        return None
    output = format_day(
        prepared,
        day,
        channel_id='xmltv-fallback',
        config=config,
        opts=opts,
    )
    if not output:
        return None
    return {
        'feed_id': feed.pk,
        'channel_id': channel_id,
        'channel_name': display_name,
        'logo': logo,
        'records': output,
    }


@lru_cache(maxsize=256)
def _fallback_database_cached(data_dir, feed_pk, url, snapshot, updated):
    del data_dir, updated
    history = history_path(feed_pk)
    if history.is_file():
        try:
            with _sqlite_readonly(history) as db:
                row = db.execute(
                    "SELECT value FROM meta WHERE key='url'"
                ).fetchone()
            if row and row[0] == url:
                return history.resolve()
        except sqlite3.Error:
            pass
    if not re.fullmatch(rf'{feed_pk}-[a-f0-9]{{32}}', snapshot):
        raise ValueError('请先更新 XMLTV 来源。')
    root = directory().resolve()
    database = (root / snapshot / 'index.sqlite3').resolve()
    if root not in database.parents or not database.is_file():
        raise ValueError('XMLTV 本地快照不存在，请先更新来源。')
    return database


def _fallback_database(feed):
    updated = feed.last_updated.isoformat() if feed.last_updated else ''
    return _fallback_database_cached(
        str(settings.DATA_DIR),
        feed.pk,
        feed.url,
        feed.snapshot,
        updated,
    )


def fallback_programmes(channel_names, day, *, fuzzy=True):
    """Resolve a day's programmes from the first matching XMLTV source.

    Name candidates are tried in order across sources with
    ``diyp_fallback_enabled`` enabled, whether or not their automatic update
    schedule is enabled. This is a read-only fallback for DIYP requests and
    never writes into the main EPG table.
    """
    from .options import options
    from .runtime_config import get_config

    keys = []
    for name in channel_names:
        key = name_key(name)
        if key and key not in keys:
            keys.append(key)
    if not keys:
        return None
    feeds = list(
        XmltvFeed.objects.filter(diyp_fallback_enabled=True)
        .exclude(snapshot='')
        .order_by('priority', 'pk')
    )
    if not feeds:
        return None
    config = get_config()
    opts = options(config)
    midnight = timezone.make_aware(
        datetime.datetime.combine(day, datetime.time.min)
    )
    next_midnight = midnight + datetime.timedelta(days=1)
    indexed = []
    for feed in feeds:
        try:
            database = _fallback_database(feed)
            stamp = database.stat().st_mtime_ns
            index = _snapshot_channel_index(str(database), stamp)
            indexed.append((feed, database, index))
        except (OSError, sqlite3.Error, ValueError):
            continue

    # Exact matches across every XMLTV source take precedence over fuzzy ones.
    for key in keys:
        for feed, database, index in indexed:
            matches = sorted(
                index.get(key, ()),
                key=lambda item: (
                    0 if name_key(item[2]) == key else 1,
                    0 if name_key(item[1]) == key else 1,
                    item[0],
                ),
            )
            for entry in matches:
                result = _fallback_candidate(
                    database, feed, entry, day, config, opts,
                    midnight, next_midnight,
                )
                if result:
                    return result

    if not fuzzy:
        return None

    # Follow iptv-tool's ordering: database names beginning with the query
    # (shortest first), then database names contained in the query (longest
    # first). Untrusted snapshot contents were already parsed and capped.
    for query_key in keys:
        forward = []
        reverse = []
        for feed_rank, (feed, database, index) in enumerate(indexed):
            for db_key, entries in index.items():
                if not db_key or db_key == query_key:
                    continue
                if '4k' in db_key and '4k' not in query_key:
                    continue
                if generic_channel_conflict(query_key, db_key):
                    continue
                if fuzzy_key_match(query_key, db_key, prefix_only=True):
                    forward.append((len(db_key), feed_rank, feed, database, entries))
                elif fuzzy_key_match(db_key, query_key):
                    reverse.append((-len(db_key), feed_rank, feed, database, entries))
        seen = set()
        for _length, _feed_rank, feed, database, entries in (
            sorted(forward, key=lambda item: (item[0], item[1]))
            + sorted(reverse, key=lambda item: (item[0], item[1]))
        ):
            for entry in entries:
                identity = (feed.pk, entry[0])
                if identity in seen:
                    continue
                seen.add(identity)
                result = _fallback_candidate(
                    database, feed, entry, day, config, opts,
                    midnight, next_midnight,
                )
                if result:
                    return result
                if len(seen) >= 200:
                    break
            if len(seen) >= 200:
                break
    return None


def get_programmes(channel, value, date):
    pk, external_id = split_identifier(value)
    feed = XmltvFeed.objects.get(pk=pk, enabled=True)
    database = _snapshot_database(feed)
    with _sqlite_readonly(database) as db:
        if not db.execute('SELECT 1 FROM channels WHERE id=?', (external_id,)).fetchone():
            raise ValueError('XMLTV 频道 ID 无效：当前快照未包含此频道，请检查来源目录。')
        records = list(db.execute('SELECT start,stop,title,description FROM programmes WHERE channel=? AND date=? ORDER BY start', (external_id, date.isoformat())))
        # Missing stops are inferred only when a later programme is actually present.
        next_day = db.execute('SELECT start FROM programmes WHERE channel=? AND date>? ORDER BY start LIMIT 1', (external_id,date.isoformat())).fetchone()
    epgs = []
    for i, (start, stop, title, desc) in enumerate(records):
        inferred = stop is None
        if not stop:
            stop = records[i+1][0] if i+1 < len(records) else (next_day[0] if next_day else None)
        epgs.append({'channel_id': channel.pk, 'starttime': datetime.datetime.fromisoformat(start),
            'endtime': datetime.datetime.fromisoformat(stop) if stop else None,
            'title': title, 'desc': desc, 'program_date': date, 'inferred_end': bool(inferred and stop)})
    message=('XMLTV 本地快照' if epgs else 'XMLTV 最近更新失败，旧快照未提供请求日期的节目。'
             if feed.last_error else 'XMLTV 本地快照未提供请求日期的节目。')
    return {'success': int(bool(epgs)), 'epgs': epgs, 'msg': message, 'ban': 0,
        'empty_confirmed': not epgs and not feed.last_error,
        'origin_updated_at': feed.last_updated.isoformat() if feed.last_updated else '',
        'origin_name': feed.name, 'origin_stale': bool(feed.last_error)}


def refresh_feeds_for_task(task):
    """Bound each feed in a child process; failures must not block normal spiders."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import subprocess
    import sys
    from .models import Task
    from .options import options
    rows = XmltvFeed.objects.filter(enabled=True)
    if 'feed_ids' in task.params:
        rows = rows.filter(pk__in=task.params['feed_ids'])
    feeds = list(rows)
    if not feeds:
        return []
    opts = options()
    timeout = opts['xmltv_source_timeout_seconds']
    workers = max(1, min(int(opts.get('source_concurrency') or 1), len(feeds)))
    root = directory()
    results_by_feed = {}
    completed = 0
    Task.objects.filter(pk=task.pk).update(
        summary=f'正在更新 XMLTV：{len(feeds)} 个来源并发更新（最多 {workers} 个）',
    )
    print(
        f'XMLTV 并发更新 {len(feeds)} 个来源，最多 {workers} 个同时运行',
        flush=True,
    )

    def run_one(feed, output):
        try:
            child = subprocess.run(
                [sys.executable, '-m', 'web.xmltv_runner', str(feed.pk), str(output)],
                timeout=timeout,
            )
            if not output.exists():
                raise RuntimeError(f'更新进程退出但未返回结果（退出码 {child.returncode}）')
            result = json.loads(output.read_text(encoding='utf-8'))
            if (
                not isinstance(result, dict)
                or result.get('status') not in ('success', 'failed')
                or (child.returncode and result['status'] != 'failed')
                or (result['status'] == 'failed' and not isinstance(result.get('error'), str))
            ):
                raise RuntimeError('更新进程返回格式异常')
            return result, False
        except subprocess.TimeoutExpired:
            return {
                'feed_id': feed.pk,
                'status': 'failed',
                'error': f'文件更新超过任务中心设置的 {timeout} 秒；已保留原有数据。',
            }, True
        except Exception as exc:
            return {
                'feed_id': feed.pk,
                'status': 'failed',
                'error': failure_message(exc, '更新进程'),
            }, False
        finally:
            output.unlink(missing_ok=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {}
        for feed in feeds:
            output = root / f'result-{task.pk}-{feed.pk}.json'
            output.unlink(missing_ok=True)
            futures[pool.submit(run_one, feed, output)] = feed
        for future in as_completed(futures):
            feed = futures[future]
            try:
                result, timed_out = future.result()
            except Exception as exc:
                result, timed_out = {
                    'feed_id': feed.pk,
                    'status': 'failed',
                    'error': failure_message(exc, '更新进程'),
                }, False
            if timed_out:
                from .observability import observe
                observe(
                    f'xmltv:{feed.pk}', 'xmltv', False, result['error'],
                    elapsed=timeout, category='unknown', context=feed.name,
                )
            if result['status'] == 'failed':
                XmltvFeed.objects.filter(pk=feed.pk).update(last_error=result['error'])
            result['name'] = feed.name
            results_by_feed[feed.pk] = result
            completed += 1
            ordered = [results_by_feed[item.pk] for item in feeds if item.pk in results_by_feed]
            Task.objects.filter(pk=task.pk).update(
                details=ordered,
                summary=f'正在更新 XMLTV：{completed}/{len(feeds)} 个来源完成',
            )
            print(f"XMLTV {feed.name}: {result['status']}", flush=True)
            if result.get('error'):
                print(result['error'], flush=True)
    return [results_by_feed[feed.pk] for feed in feeds]
