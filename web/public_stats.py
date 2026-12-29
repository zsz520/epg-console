"""Privacy-preserving aggregates for the public DIYP and icon endpoints."""
import datetime

from django.db import DatabaseError, connection, transaction
from django.db.models import Max, Q, Sum
from django.utils import timezone


ENDPOINTS = ('diyp', 'icon')
MAX_CHANNEL_ID = 9_223_372_036_854_775_807
DATE_WINDOW_DAYS = 31
OTHER_DATE = datetime.date(1970, 1, 1)


def _channel_id(value):
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(MAX_CHANNEL_ID, parsed))


def mark(request, endpoint, *, channel_id=0, request_date=None, hit=False):
    """Attach bounded metadata for the middleware without storing query text."""
    if endpoint not in ENDPOINTS:
        endpoint = 'diyp'
    query_date = request_date or timezone.localdate()
    if isinstance(query_date, str):
        try:
            query_date = datetime.date.fromisoformat(query_date)
        except ValueError:
            query_date = timezone.localdate()
    request._epg_public_access = {
        'endpoint': endpoint,
        'channel_id': _channel_id(channel_id),
        'request_date': query_date.isoformat(),
        'hit': bool(hit),
    }


def _created_at(value):
    if isinstance(value, datetime.datetime):
        created = value
    elif isinstance(value, str):
        try:
            created = datetime.datetime.fromisoformat(value)
        except ValueError:
            created = timezone.now()
    else:
        created = timezone.now()
    if timezone.is_naive(created):
        created = timezone.make_aware(created)
    return created


def normalize_entry(entry):
    """Return one safe stat tuple or None.

    Only access day, endpoint, local channel ID, query date, hit flag,
    status and duration are retained. Requested channel text and query strings
    never enter this structure.
    """
    if not isinstance(entry, dict):
        return None
    meta = entry.get('public_access')
    if not isinstance(meta, dict):
        return None
    endpoint = str(meta.get('endpoint') or '')
    if endpoint not in ENDPOINTS:
        return None
    created = _created_at(entry.get('created_at'))
    day = timezone.localtime(created).date()
    raw_date = meta.get('request_date')
    try:
        request_date = (
            datetime.date.fromisoformat(raw_date)
            if isinstance(raw_date, str)
            else day
        )
    except ValueError:
        request_date = day
    if abs((request_date - day).days) > DATE_WINDOW_DAYS:
        request_date = OTHER_DATE
    try:
        status = max(0, min(32767, int(entry.get('status') or 0)))
    except (TypeError, ValueError):
        return None
    try:
        duration = max(0, min(2_147_483_647, int(entry.get('duration_ms') or 0)))
    except (TypeError, ValueError):
        duration = 0
    return (
        day,
        endpoint,
        _channel_id(meta.get('channel_id')),
        request_date,
        bool(meta.get('hit')),
        status,
        duration,
    )


def aggregate(entries):
    """Collapse normalized tuples by every stored dimension."""
    buckets = {}
    for row in entries:
        if not row:
            continue
        key = row[:6]
        current_bucket = buckets.get(key)
        duration = row[6]
        if current_bucket is None:
            buckets[key] = [1, duration, duration]
        else:
            current_bucket[0] += 1
            current_bucket[1] += duration
            current_bucket[2] = max(current_bucket[2], duration)
    return [
        (*key, count, total, maximum)
        for key, (count, total, maximum) in buckets.items()
    ]


def _orm_write(rows):
    from .models import PublicAccessStat
    for (
        day, endpoint, channel_id, request_date, hit, status,
        count, total, maximum,
    ) in rows:
        for _ in range(3):
            try:
                with transaction.atomic():
                    row = (
                        PublicAccessStat.objects.select_for_update()
                        .filter(
                            day=day,
                            endpoint=endpoint,
                            channel_id=channel_id,
                            request_date=request_date,
                            hit=hit,
                            status=status,
                        )
                        .first()
                    )
                    if row is None:
                        PublicAccessStat.objects.create(
                            day=day,
                            endpoint=endpoint,
                            channel_id=channel_id,
                            request_date=request_date,
                            hit=hit,
                            status=status,
                            request_count=count,
                            duration_total_ms=total,
                            duration_max_ms=maximum,
                        )
                    else:
                        row.request_count += count
                        row.duration_total_ms += total
                        row.duration_max_ms = max(
                            row.duration_max_ms, maximum
                        )
                        row.save(update_fields=[
                            'request_count', 'duration_total_ms',
                            'duration_max_ms', 'updated_at',
                        ])
                break
            except DatabaseError:
                if _ == 2:
                    raise


def write_stats(rows):
    """Upsert aggregated rows in one batch on SQLite and PostgreSQL."""
    if not rows:
        return 0
    from .models import PublicAccessStat

    now = timezone.now()
    vendor = connection.vendor
    if vendor not in ('postgresql', 'sqlite'):
        with transaction.atomic():
            _orm_write(rows)
        return len(rows)

    quote = connection.ops.quote_name
    table = quote(PublicAccessStat._meta.db_table)
    columns = [
        'day', 'endpoint', 'channel_id', 'request_date', 'hit', 'status',
        'request_count', 'duration_total_ms', 'duration_max_ms', 'updated_at',
    ]
    quoted_columns = ', '.join(quote(column) for column in columns)
    placeholders = ', '.join(['%s'] * len(columns))
    conflict_columns = ', '.join(
        quote(column)
        for column in (
            'day', 'endpoint', 'channel_id', 'request_date', 'hit', 'status',
        )
    )
    max_duration = (
        f'GREATEST({table}.{quote("duration_max_ms")}, '
        f'excluded.{quote("duration_max_ms")})'
        if vendor == 'postgresql'
        else f'MAX({table}.{quote("duration_max_ms")}, '
             f'excluded.{quote("duration_max_ms")})'
    )
    sql = (
        f'INSERT INTO {table} ({quoted_columns}) '
        f'VALUES ({placeholders}) '
        f'ON CONFLICT ({conflict_columns}) DO UPDATE SET '
        f'{quote("request_count")} = {table}.{quote("request_count")} '
        f'+ excluded.{quote("request_count")}, '
        f'{quote("duration_total_ms")} = {table}.{quote("duration_total_ms")} '
        f'+ excluded.{quote("duration_total_ms")}, '
        f'{quote("duration_max_ms")} = {max_duration}, '
        f'{quote("updated_at")} = excluded.{quote("updated_at")}'
    )
    params = [(*row, now) for row in rows]
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.executemany(sql, params)
    return len(rows)


def record_entries(entries):
    normalized = [normalize_entry(entry) for entry in entries]
    return write_stats(aggregate(normalized))


def record_entry(entry):
    return record_entries([entry])


def overview(day):
    """Summarise one day's public endpoint traffic for dashboards and logs."""
    from .models import Channel, PublicAccessStat

    queryset = PublicAccessStat.objects.filter(day=day)

    def metric(values):
        requests = int(values.get('requests') or 0)
        hits = int(values.get('hits') or 0)
        duration = int(values.get('duration_total') or 0)
        return {
            'requests': requests,
            'hits': hits,
            'misses': max(0, requests - hits),
            'hit_rate': (hits * 100 / requests) if requests else 0,
            'average_ms': (duration / requests) if requests else 0,
            'duration_total': duration,
            'max_duration_ms': int(values.get('max_duration') or 0),
            'errors': int(values.get('errors') or 0),
            'server_errors': int(values.get('server_errors') or 0),
        }

    endpoint_rows = {
        row['endpoint']: row
        for row in queryset.values('endpoint').annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
            duration_total=Sum('duration_total_ms'),
            max_duration=Max('duration_max_ms'),
            errors=Sum('request_count', filter=Q(status__gte=400)),
            server_errors=Sum('request_count', filter=Q(status__gte=500)),
        )
    }
    by_endpoint = {
        'diyp': metric(endpoint_rows.get('diyp', {})),
        'icon': metric(endpoint_rows.get('icon', {})),
    }
    total_values = {
        key: sum(row.get(key) or 0 for row in endpoint_rows.values())
        for key in (
            'requests', 'hits', 'duration_total', 'max_duration',
            'errors', 'server_errors',
        )
    }
    groups = list(
        queryset.values('endpoint', 'channel_id', 'request_date')
        .annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
            duration_total=Sum('duration_total_ms'),
            max_duration=Max('duration_max_ms'),
            errors=Sum('request_count', filter=Q(status__gte=400)),
            server_errors=Sum('request_count', filter=Q(status__gte=500)),
        )
        .order_by('-requests', 'endpoint', 'channel_id', 'request_date')[:20]
    )
    top_groups = list(
        queryset.values('channel_id')
        .annotate(
            requests=Sum('request_count'),
            hits=Sum('request_count', filter=Q(hit=True)),
        )
        .order_by('-requests', 'channel_id')[:5]
    )
    channel_ids = {
        row['channel_id'] for row in groups if row['channel_id']
    } | {
        row['channel_id'] for row in top_groups if row['channel_id']
    }
    channel_names = dict(
        Channel.objects.filter(pk__in=channel_ids).values_list('pk', 'name')
    )
    for row in groups:
        row.update(metric(row))
        channel_id = row['channel_id']
        if channel_id == 0:
            row['channel_label'] = '未识别频道'
        else:
            name = channel_names.get(channel_id)
            row['channel_label'] = (
                f'#{channel_id} {name}' if name else f'#{channel_id}'
            )
        row['endpoint_label'] = (
            '台标查询' if row['endpoint'] == 'icon' else 'DIYP 节目单'
        )
        row['request_date_label'] = (
            '其他日期'
            if row['request_date'] == OTHER_DATE
            else row['request_date'].isoformat()
        )
    for row in top_groups:
        requests = int(row.get('requests') or 0)
        hits = int(row.get('hits') or 0)
        channel_id = row['channel_id']
        row['requests'] = requests
        row['hits'] = hits
        row['misses'] = max(0, requests - hits)
        row['channel_label'] = (
            f'#{channel_id} {channel_names[channel_id]}'
            if channel_id and channel_id in channel_names
            else (f'#{channel_id}' if channel_id else '未识别频道')
        )
        row['hit_rate'] = (hits * 100 / requests) if requests else 0
    return {
        'day': day,
        'diyp': by_endpoint['diyp'],
        'icon': by_endpoint['icon'],
        'total': metric(total_values),
        'rows': groups,
        'top_channels': top_groups[:3],
    }
