"""Channel catalogue validation, refresh and conservative name-based merging."""
import datetime
from functools import lru_cache
import re
import unicodedata
from django.core.exceptions import ValidationError
from django.db import transaction
from utils.general import cht_to_chs

from crawl.source_registry import get_source_names
SOURCE_NAMES = get_source_names()


def queue_new_source_catalogs():
    """Queue first catalogues at worker startup, with no network I/O here.

    Existing snapshots (including inactive rows) count as initialized. Failed
    first fetches can be retried at the next restart without a permanent marker.
    The caller holds the worker lock, so concurrent workers cannot enqueue twice.
    """
    from crawl.source_registry import registry
    from .models import Channel_list, Task
    from .tasks import enqueue
    from .runtime_config import get_config
    from .options import options

    config = get_config()
    opts = options(config)
    sources, _ = registry()
    existing = set(Channel_list.objects.values_list('source', flat=True).distinct())
    pending = list(Task.objects.filter(kind='catalog', status__in=['queued', 'running']))
    full_pending = any(not task.source and not task.params.get('sources') and not task.params.get('channel_ids') for task in pending)
    created = []
    if config.auto_catalog and opts['catalog_refresh_on_restart'] and not pending:
        task, new = enqueue('catalog', params={'startup_refresh': True})
        if new:
            task.summary = '已按启动刷新设置排队更新频道目录。'
            task.save(update_fields=['summary'])
            created.append(task)
        full_pending = True
    if not opts['catalog_bootstrap_new_sources']:
        return created
    busy = {task.source for task in pending}
    busy.update(source for task in pending for source in task.params.get('sources', []))
    # A full refresh may be limited to selected sources. New files outside that
    # range still get their own first catalogue when bootstrapping is enabled.
    all_pending = any(task.params.get('all_sources') for task in pending)
    covered = set(sources if all_pending else (opts['catalog_sources'] or sources)) if full_pending else set()
    attempted = set(Task.objects.filter(kind='catalog', params__startup_catalog=True,
        status__in=['failed', 'cancelled']).values_list('source', flat=True))
    for source, entry in sources.items():
        if not entry.external or not entry.channels or source in existing or source in busy or source in covered:
            continue
        if not opts['catalog_retry_failed_on_restart'] and source in attempted:
            continue
        task, new = enqueue('catalog', source=source, params={'startup_catalog': True})
        if new:
            task.summary = '发现新来源，已自动排队抓取首次频道目录。'
            task.save(update_fields=['summary'])
            created.append(task)
            print(f'新来源 {entry.name} ({source})：频道目录任务 #{task.pk} 已自动排队。', flush=True)
    return created


@lru_cache(maxsize=16384)
def name_key(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', cht_to_chs(value or ''))).casefold()


_FORMAT_SUFFIXES = (
    '超高清', '超清', '高清', '标清', '蓝光', 'fhd', 'hd', '4k', '8k',
)
_GENERIC_CHANNEL_NAMES = frozenset({
    '新闻', '新闻综合', '综合', '资讯', '热点', '问政',
    '都市', '城市', '民生', '公共', '经济', '经济生活', '生活',
    '文旅', '文化旅游', '文化', '旅游', '影视', '影视剧',
    '电影', '电视剧', '电视剧场', '影院', '体育', '少儿',
    '少儿动画', '少儿动漫', '动画', '动漫', '科教', '科技',
    '教育', '法治', '政法', '音乐', '文艺', '综艺', '戏曲',
    '购物', '健康', '养生', '农业', '农林', '乡村', '交通',
    '气象', '纪录', '纪录片', '纪实', '财经', '卫视',
})


def is_generic_channel_name(value):
    """Return True for bare genre names that do not identify a locality."""
    key = name_key(value)
    while key:
        before = key
        if key.endswith('频道'):
            key = key[:-2]
        for suffix in _FORMAT_SUFFIXES:
            if key.endswith(suffix):
                key = key[:-len(suffix)]
                break
        if key == before:
            break
    return key in _GENERIC_CHANNEL_NAMES


def generic_channel_conflict(left, right):
    """Do not fuzzy-match a bare genre name against a qualified channel."""
    return is_generic_channel_name(left) != is_generic_channel_name(right)


def _digit_boundary_safe(query, candidate, start):
    end = start + len(query)
    if start > 0 and query[0].isdigit() and candidate[start - 1].isdigit():
        return False
    if end < len(candidate) and query[-1].isdigit() and candidate[end].isdigit():
        return False
    return True


def fuzzy_key_match(query, candidate, *, prefix_only=False):
    """Match normalized names without crossing numeric channel boundaries."""
    if not query or not candidate or query == candidate:
        return False
    if prefix_only:
        return (
            candidate.startswith(query)
            and _digit_boundary_safe(query, candidate, 0)
        )
    start = 0
    while True:
        position = candidate.find(query, start)
        if position < 0:
            return False
        if _digit_boundary_safe(query, candidate, position):
            return True
        start = position + 1


def search_catalog(rows,query):
    """Each search term may match a name, provider label or raw/mapping ID."""
    from django.db.models import Q
    from .models import XmltvFeed
    terms=query.strip()[:100].split()
    if not terms:return rows
    feeds=list(XmltvFeed.objects.values_list('pk','name'))
    for term in terms:
        normalized=name_key(term)
        providers=[key for key,label in SOURCE_NAMES.items() if normalized in name_key(key) or normalized in name_key(label)]
        matching=Q(out_name__icontains=term)|Q(normalized_name__icontains=normalized)|Q(out_channel_id__icontains=term)|Q(search_identifier__icontains=term)|Q(source__in=providers)
        for pk,name in feeds:
            if normalized in name_key('XMLTV · '+name):
                matching|=Q(source='xmltv',out_channel_id__startswith=f'{pk}:')
        rows=rows.filter(matching)
    return rows


def mapping_key(source, identifier):
    if source == 'xmltv':
        if not re.fullmatch(r'[1-9]\d*:[A-Za-z0-9_+/-]+={0,2}', identifier):
            raise ValidationError('XMLTV ID 格式应为 来源编号:频道编码，请从来源目录选择。')
        return source, identifier.split(':', 1)[0]
    return source, ''


def parse_mapping_entries(value):
    result, seen = [], {}
    remaining = (value or '').strip()
    for match in re.finditer(r'<([\w]+):([^<>]+)>', remaining):
        source, identifier = match.groups()
        identifier = identifier.strip()
        if not identifier:
            raise ValidationError('来源 ID 不能为空。')
        key = mapping_key(source, identifier)
        if key in seen:
            if seen[key] != identifier:
                raise ValidationError(f'{SOURCE_NAMES.get(source, source)} 的同一来源文件存在不同频道 ID，请只保留一个。' if source=='xmltv' else f'{SOURCE_NAMES.get(source, source)} 存在不同 ID，请只保留一个。')
            continue
        seen[key] = identifier
        result.append((source, identifier))
    if re.sub(r'<([\w]+):([^<>]+)>', '', remaining).strip():
        raise ValidationError('来源 ID 格式应为 <来源:ID>，多个来源连续填写。')
    return result


def mapping_choice_key(source, identifier):
    return f'xmltv#{mapping_key(source, identifier)[1]}' if source == 'xmltv' else source


def mapping_choices(mapping, feeds=None):
    from .models import XmltvFeed
    if feeds is None:
        feeds = dict((str(pk), name) for pk, name in XmltvFeed.objects.values_list('pk', 'name')) if any(source=='xmltv' for source,_ in mapping) else {}
    return [(mapping_choice_key(source, identifier),
             'XMLTV · ' + feeds.get(identifier.split(':', 1)[0], '文件 ' + identifier.split(':', 1)[0])
             if source == 'xmltv' else SOURCE_NAMES[source])
            for source, identifier in mapping if source in SOURCE_NAMES]


def mapping_text(mapping):
    pairs = mapping.items() if hasattr(mapping, 'items') else mapping
    text = ''.join(f'<{source}:{identifier}>' for source, identifier in pairs)
    if len(text) > 300:
        raise ValidationError('合并后的来源 ID 超过 300 字符，请减少来源数量。')
    return text


def combine(mapping, rows):
    merged = list(mapping.items() if hasattr(mapping, 'items') else mapping)
    existing = {mapping_key(source, identifier): identifier for source, identifier in merged}
    for row in rows:
        if row.source not in SOURCE_NAMES:
            raise ValidationError(f'不支持来源：{row.source}')
        if not row.is_alive:
            raise ValidationError(f'{row.out_name} 的 {row.source} 条目已失效，请先刷新列表。')
        key = mapping_key(row.source, row.out_channel_id)
        if key in existing and existing[key] != row.out_channel_id:
            raise ValidationError(f'{row.out_name}：同一来源 {row.source} 有不同 ID，请分开导入或手动确认。')
        if key not in existing:
            merged.append((row.source, row.out_channel_id))
            existing[key] = row.out_channel_id
    mapping_text(merged)
    return merged


def refresh_catalog(source, items):
    """Validate the full snapshot before changing any existing catalogue rows."""
    from .models import Channel_list
    from .catalog_identifiers import searchable_identifier
    if source not in SOURCE_NAMES or not items:
        raise ValueError('来源返回空列表，原有目录保持不变。')
    valid = {}
    for item in items:
        name = cht_to_chs(str(item.get('name', '')).strip())
        ids = item.get('id', [])
        if not isinstance(ids, (list, tuple)) or not ids:
            raise ValueError('频道 ID 数据不完整，原有目录保持不变。')
        identifier = ','.join(str(x).strip() for x in ids)
        if not name or len(name) > 160 or not identifier or len(identifier) > 300 or re.search(r'[<>\r\n]', identifier):
            raise ValueError('来源返回的频道名称或 ID 无效，原有目录保持不变。')
        valid[identifier] = {
            'out_name': name, 'normalized_name': name_key(name), 'is_alive': True,
            'category': str(item.get('sort', ''))[:100],
            'regions': [str(value)[:80] for value in item.get('regions',[])][:100],
            'update_date': datetime.date.today(),
            'search_identifier': searchable_identifier(source, identifier),
        }
        # 可选台标接口失败/未提供时，不清空此前成功抓到的台标。
        if item.get('logo'):
            valid[identifier]['logo']=str(item['logo'])[:500]
    with transaction.atomic():
        existing = {
            row.out_channel_id: row
            for row in Channel_list.objects.select_for_update().filter(source=source)
        }
        from .catalog_changes import record_refresh, previous_rows
        record_refresh(source, previous_rows(existing), valid)
        create_rows, update_rows = [], []
        for identifier, fields in valid.items():
            row = existing.get(identifier)
            if row is None:
                create_rows.append(Channel_list(source=source, out_channel_id=identifier, **fields))
                continue
            for key, value in fields.items():
                setattr(row, key, value)
            update_rows.append(row)
        inactive_ids = existing.keys() - valid.keys()
        inactive = Channel_list.objects.filter(
            source=source, out_channel_id__in=inactive_ids
        ).update(is_alive=False)
        Channel_list.objects.bulk_create(create_rows, batch_size=500)
        Channel_list.objects.bulk_update(
            update_rows,
            ('out_name', 'normalized_name', 'is_alive', 'category', 'regions',
             'update_date', 'search_identifier', 'logo'),
            batch_size=500,
        )
    return {
        'source': source,
        'new': len(create_rows),
        'updated': len(update_rows),
        'inactive': inactive,
        'total': len(valid),
    }


def sync_channel_links(channel):
    """Derive directory hints from the saved pairs, never hidden picker inputs."""
    from django.db.models import Q
    from .models import Channel_list
    selected = Q(pk__in=[])
    for source, identity in parse_mapping_entries(channel.channel_id):
        selected |= Q(source=source, out_channel_id=identity)
    Channel_list.objects.filter(inner_channel_id=channel.pk).exclude(selected).update(
        inner_channel_id=99999, inner_name='')
    Channel_list.objects.filter(selected).update(inner_channel_id=channel.pk, inner_name=channel.tvg_name)


def clear_channel_links(sender, instance, **kwargs):
    from .models import Channel_list
    Channel_list.objects.filter(inner_channel_id=instance.pk).update(inner_channel_id=99999, inner_name='')


def import_catalog(ids, target_id=None):
    """One transaction, exact normalized names, explicit conflicts, no channel deletion."""
    from .models import Channel, Channel_list
    with transaction.atomic():
        rows = list(Channel_list.objects.filter(pk__in=ids).order_by('id'))
        if not rows or len(rows) != len(set(ids)):
            raise ValidationError('请选择有效的来源频道。')
        groups = {}
        for row in rows:
            groups.setdefault(name_key(row.out_name), []).append(row)
        if target_id and len(groups) != 1:
            raise ValidationError('合并到指定频道时，请只选择同一名称的来源条目。')
        channels = list(Channel.objects.all())
        created = updated = 0
        for key, group in groups.items():
            if target_id:
                matches = [c for c in channels if c.pk == int(target_id)]
                if not matches:
                    raise ValidationError('目标频道不存在。')
            else:
                matches = []
                for candidate in channels:
                    try:
                        known = parse_mapping_entries(candidate.channel_id)
                    except ValidationError:
                        known = []
                    same_id = any((row.source, row.out_channel_id) in known for row in group)
                    if same_id or key in (name_key(candidate.name), name_key(candidate.tvg_name)):
                        matches.append(candidate)
            if len(matches) > 1:
                raise ValidationError(f'{group[0].out_name} 对应多个已有频道，请指定目标频道。')
            channel = matches[0] if matches else Channel(
                name=group[0].out_name, tvg_name=group[0].out_name,
                sort=group[0].category or '其他', logo=group[0].logo or '',
                last_program_date=datetime.date(2000, 1, 1), has_epg=1, ineed=1,
            )
            mapping = combine(parse_mapping_entries(channel.channel_id), group)
            channel.channel_id = mapping_text(mapping)
            if not channel.source:
                channel.source = mapping[0][0]
            channel.full_clean()
            channel.save()
            if matches:
                updated += 1
            else:
                created += 1
                channels.append(channel)
        return {'created': created, 'updated': updated}
