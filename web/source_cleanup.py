"""Preview and remove catalogue rows whose source is no longer registered."""
from collections import defaultdict
import hashlib
import json

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from crawl import source_registry

from .catalog import parse_mapping_entries
from .models import CatalogChange, Channel, Channel_list

SALT = 'source-health-orphan-catalog-cleanup'


def _snapshot(sources=None, errors=None):
    if sources is None or errors is None:
        discovered, discovered_errors = source_registry.discover()
        sources = discovered if sources is None else sources
        errors = discovered_errors if errors is None else errors
    active = set(sources) | {'xmltv'}
    rows = list(
        Channel_list.objects.exclude(source__in=active)
        .order_by('source', 'out_channel_id')
        .values_list('source', 'out_channel_id', 'is_alive', 'inner_channel_id')
    )
    by_source = defaultdict(list)
    for row in rows:
        by_source[row[0]].append(row)

    references = defaultdict(dict)
    if by_source:
        for pk, name, channel_id in Channel.objects.values_list('pk', 'name', 'channel_id'):
            try:
                mapping = parse_mapping_entries(channel_id)
            except ValidationError:
                continue
            for source, _ in mapping:
                if source in by_source:
                    references[source][pk] = name

    pending = defaultdict(int)
    if by_source:
        for source, count in (
            CatalogChange.objects.filter(source__in=by_source, status='pending')
            .values('source')
            .annotate(count=Count('pk'))
            .values_list('source', 'count')
        ):
            pending[source] = count

    items = []
    for source in sorted(by_source):
        source_rows = by_source[source]
        channel_examples = [
            {'pk': pk, 'name': name}
            for pk, name in sorted(references[source].items())[:5]
        ]
        items.append({
            'source': source,
            'catalog_count': len(source_rows),
            'alive_count': sum(1 for row in source_rows if row[2]),
            'inactive_count': sum(1 for row in source_rows if not row[2]),
            'channel_count': len(references[source]),
            'channel_examples': channel_examples,
            'pending_changes': pending[source],
        })

    payload = {
        'active': sorted(active),
        'errors': sorted(errors or []),
        'rows': [list(row) for row in rows],
        'references': {
            source: [[pk, name] for pk, name in sorted(values.items())]
            for source, values in sorted(references.items())
        },
        'pending': sorted(pending.items()),
    }
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True).encode()
    ).hexdigest()
    summary = {
        'source_count': len(items),
        'catalog_count': sum(item['catalog_count'] for item in items),
        'channel_count': len(set().union(*(set(refs) for refs in references.values()))),
        'pending_changes': sum(item['pending_changes'] for item in items),
    }
    return {'items': items, 'errors': list(errors or []), 'digest': digest, 'summary': summary}


def snapshot(sources=None, errors=None):
    return _snapshot(sources, errors)


def preview(user, sources=None, errors=None):
    state = _snapshot(sources, errors)
    ids = [item['source'] for item in state['items']]
    if not ids:
        raise ValidationError('当前没有未加载来源的目录记录。')
    token = signing.dumps(
        {'sources': ids, 'digest': state['digest'], 'user': user.pk},
        salt=SALT,
        compress=True,
    )
    return state['items'], token


def apply(token, user, allow_errors=False):
    try:
        data = signing.loads(token, salt=SALT, max_age=1800)
    except signing.BadSignature:
        raise ValidationError('清理确认已失效，请重新预览。') from None
    if data.get('user') != user.pk:
        raise ValidationError('清理确认与当前账号不符，请重新预览。')
    state = _snapshot()
    ids = [item['source'] for item in state['items']]
    if state['errors'] and not allow_errors:
        raise ValidationError('当前存在来源加载错误，请先确认不是来源文件暂时不可用。')
    if sorted(data.get('sources', [])) != ids or data.get('digest') != state['digest']:
        raise ValidationError('来源目录或加载状态已变化，请重新预览。')
    with transaction.atomic():
        deleted = Channel_list.objects.filter(source__in=ids).delete()[0]
        dismissed = CatalogChange.objects.filter(
            source__in=ids, status='pending'
        ).update(status='dismissed', handled_at=timezone.now(), handled_by=user)
    return {
        'sources': len(ids),
        'catalog_rows': deleted,
        'pending_changes': dismissed,
        'channel_count': state['summary']['channel_count'],
    }
