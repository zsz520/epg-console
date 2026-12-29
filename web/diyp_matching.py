"""DIYP channel, programme and logo resolution.

EPG and logo matching are intentionally independent. A player can request a
format-specific name such as ``北京卫视4K`` while using the ordinary channel's
programmes and a dedicated 4K logo. XMLTV snapshots provide a read-only
fallback when no enabled local channel has programmes for the requested day.
"""
from functools import lru_cache
import sqlite3
import time
from types import SimpleNamespace
from urllib.parse import urljoin

from django.db.models import Case, IntegerField, Q, Value, When

from .catalog import (
    fuzzy_key_match,
    generic_channel_conflict,
    name_key,
)
from .models import Channel, Channel_list, Epg, XmltvFeed
from .options import options
from .logos import readable_url, validate_url


class ChannelAmbiguous(ValueError):
    pass


def _ordered(values):
    result = []
    for value in values:
        if value and value not in result:
            result.append(value)
    return result


def epg_name_candidates(original, standardized, opts):
    del opts
    return _ordered([standardized, original])


def logo_name_candidates(original, standardized):
    return _ordered([original, standardized])


def exact_channel(channels, name):
    if not name:
        return None
    return (
        channels.filter(Q(tvg_name=name) | Q(tvg_id=name) | Q(name=name))
        .annotate(_match_rank=Case(
            When(tvg_name=name, then=Value(0)),
            When(tvg_id=name, then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        ))
        .order_by('_match_rank', '-ineed', '-has_epg', 'pk')
        .only('pk', 'name', 'tvg_name', 'tvg_id', 'logo', 'ineed', 'has_epg')
        .first()
    )


def _fuzzy_rows(
    queries, rows, names_of, order_of=lambda row: (), *,
    prefix_only=False,
):
    output = []
    seen = set()
    for query in queries:
        query_key = name_key(query)
        if not query_key:
            continue
        forward = []
        reverse = []
        for row in rows:
            keys = [
                name_key(value)
                for value in names_of(row)
                if value
            ]
            compatible_keys = [
                key for key in keys
                if not ('4k' in key and '4k' not in query_key)
                and not generic_channel_conflict(query_key, key)
            ]
            forward_lengths = [
                len(key)
                for key in compatible_keys
                if key and key != query_key
                and fuzzy_key_match(
                    query_key, key, prefix_only=prefix_only
                )
            ]
            if forward_lengths:
                forward.append((
                    min(forward_lengths),
                    order_of(row),
                    row.pk,
                    row,
                ))
            reverse_lengths = [
                len(key)
                for key in compatible_keys
                if key and key != query_key
                and fuzzy_key_match(key, query_key)
            ]
            if reverse_lengths:
                reverse.append((
                    -max(reverse_lengths),
                    order_of(row),
                    row.pk,
                    row,
                ))
        for _length, _order, pk, row in (
            sorted(forward, key=lambda item: item[:3])
            + sorted(reverse, key=lambda item: item[:3])
        ):
            if pk in seen:
                continue
            seen.add(pk)
            output.append(row)
    return output


def _channel_rows(channels, context=None):
    if context is not None and 'channel_rows' in context:
        return context['channel_rows']
    rows = list(
        channels.only('pk', 'name', 'tvg_name', 'tvg_id', 'logo', 'ineed', 'has_epg')
    )
    if context is not None:
        context['channel_rows'] = rows
    return rows


def _fuzzy_local_channels(channels, names, opts, context=None):
    if not opts.get('diyp_fuzzy_enabled', True):
        return []
    rows = [
        row for row in _channel_rows(channels, context)
        if row.ineed == 1 and row.has_epg == 1
    ]
    return _fuzzy_rows(
        names,
        rows,
        lambda row: (row.name, row.tvg_name),
        lambda row: (-int(bool(row.ineed)), -int(bool(row.has_epg))),
        prefix_only=True,
    )


def _channel_epg(channel, day, config, opts):
    if channel is None or channel.ineed != 1 or channel.has_epg != 1:
        return []
    return Epg.get_single_epg(
        Epg,
        channel,
        day,
        config=config,
        opts=opts,
        require_real=True,
    )


def _safe_logo(value, base):
    if not value or not isinstance(value, str):
        return ''
    try:
        return readable_url(validate_url(urljoin(base, value.strip())))
    except ValueError:
        return ''


def _channel_logo(name, base, context=None):
    if context is not None and 'channel_rows' in context:
        folded = name.casefold()
        for field in ('tvg_name', 'tvg_id', 'name'):
            matches = sorted(
                (
                    row for row in context['channel_rows']
                    if (getattr(row, field) or '').casefold() == folded
                ),
                key=lambda row: (-int(bool(row.ineed)), -int(bool(row.has_epg)), row.pk),
            )
            for row in matches[:10]:
                icon = _safe_logo(row.logo, base)
                if icon:
                    return icon
        return ''
    channels = Channel.objects.exclude(
        Q(logo__isnull=True) | Q(logo='')
    )
    for field in ('tvg_name', 'tvg_id', 'name'):
        rows = channels.filter(**{f'{field}__iexact': name}).order_by(
            '-ineed', '-has_epg', 'pk'
        )[:10]
        for row in rows:
            icon = _safe_logo(row.logo, base)
            if icon:
                return icon
    return ''


def _mapping_logo(name, base):
    from .logo_cache import mapping_logo
    value = mapping_logo(name)
    return _safe_logo(value, base) if value else ''


def _fuzzy_mapping_logo(names, base):
    from .logo_cache import fuzzy_rows
    rows = fuzzy_rows()
    for row in _fuzzy_rows(
        names,
        rows,
        lambda item: (item.channel_name,),
        lambda item: (),
    ):
        icon = _safe_logo(row.logo_url, base)
        if icon:
            return icon
    return ''


def _fuzzy_channel_logo(names, base, context=None):
    rows = [
        row for row in _channel_rows(Channel.objects.all(), context)
        if (row.logo or '').strip()
    ]
    for row in _fuzzy_rows(
        names,
        rows,
        lambda item: (item.name, item.tvg_name),
        lambda item: (-int(bool(item.ineed)), -int(bool(item.has_epg))),
    ):
        icon = _safe_logo(row.logo, base)
        if icon:
            return icon
    return ''


def _xmltv_catalog_logo(names, base):
    from .xmltv import (
        _snapshot_database,
        _snapshot_channel_index,
        split_identifier,
    )
    feed_order = _xmltv_feed_order()
    feeds = list(
        XmltvFeed.objects.filter(diyp_fallback_enabled=True)
        .exclude(snapshot='')
        .order_by('priority', 'pk')
    )
    for name in names:
        key = name_key(name)
        matches = []
        live = list(
            Channel_list.objects.filter(
                source='xmltv',
                is_alive=1,
                normalized_name=key,
            )
            .exclude(Q(logo__isnull=True) | Q(logo=''))
            .only('pk', 'out_name', 'out_channel_id', 'logo')[:100]
        )
        represented = set()
        for row in live:
            try:
                represented.add(split_identifier(row.out_channel_id))
            except (TypeError, ValueError):
                pass
            icon = _safe_logo(row.logo, base)
            if not icon:
                continue
            matches.append((
                0 if row.out_name.casefold() == name.casefold() else 1,
                feed_order.get(_xmltv_row_feed_id(row), len(feed_order)),
                row.pk,
                icon,
            ))
        for feed in feeds:
            try:
                database = _snapshot_database(feed)
                stamp = database.stat().st_mtime_ns
                index = _snapshot_channel_index(str(database), stamp)
            except (OSError, sqlite3.Error, ValueError):
                continue
            seen_channels = set()
            for channel_id, display_name, _alias, logo in index.get(key, ()):
                if (
                    not logo
                    or (feed.pk, channel_id) in represented
                    or channel_id in seen_channels
                ):
                    continue
                seen_channels.add(channel_id)
                icon = _safe_logo(logo, base)
                if not icon:
                    continue
                matches.append((
                    0 if display_name.casefold() == name.casefold() else 1,
                    feed_order.get(feed.pk, len(feed_order)),
                    0,
                    icon,
                ))
        if matches:
            return sorted(matches, key=lambda item: item[:3])[0][3]
    return ''


def _fuzzy_xmltv_catalog_logo(names, base):
    feed_order = _xmltv_feed_order()
    rows = _xmltv_catalog_rows()

    def order_of(row):
        return (
            feed_order.get(_xmltv_row_feed_id(row), len(feed_order)),
        )

    for row in _fuzzy_rows(
        names,
        rows,
        _xmltv_catalog_keys,
        order_of,
    ):
        icon = _safe_logo(row.logo, base)
        if icon:
            return icon
    return ''


def _xmltv_feed_order():
    return {
        pk: rank
        for rank, pk in enumerate(
            XmltvFeed.objects.order_by('priority', 'pk').values_list('pk', flat=True)
        )
    }


def _xmltv_row_feed_id(row):
    prefix = str(getattr(row, 'out_channel_id', '')).split(':', 1)[0]
    return int(prefix) if prefix.isdecimal() else 0


def _xmltv_catalog_keys(row):
    snapshot_keys = getattr(row, '_normalized_names', None)
    if snapshot_keys is not None:
        return snapshot_keys
    return _ordered([
        name_key(getattr(row, 'out_name', '')),
        getattr(row, 'normalized_name', ''),
    ])


def _xmltv_catalog_rows():
    """Combine alive source-catalog rows with authorities from fallback snapshots."""
    feeds = list(
        XmltvFeed.objects.filter(diyp_fallback_enabled=True)
        .exclude(snapshot='')
        .order_by('priority', 'pk')
    )
    signature = tuple(
        (
            feed.pk,
            feed.snapshot,
            feed.priority,
            feed.last_updated.isoformat() if feed.last_updated else '',
        )
        for feed in feeds
    )
    return _xmltv_catalog_rows_cached(
        str(_data_directory()),
        signature,
        int(time.monotonic() // 15),
    )


def _data_directory():
    from django.conf import settings
    return settings.DATA_DIR


@lru_cache(maxsize=8)
def _xmltv_catalog_rows_cached(data_dir, feed_signature, bucket):
    del data_dir, bucket
    from .xmltv import (
        _snapshot_database,
        _snapshot_channel_index,
        split_identifier,
    )
    rows = list(
        Channel_list.objects.filter(source='xmltv', is_alive=1)
        .exclude(Q(logo__isnull=True) | Q(logo=''))
        .only(
            'pk', 'out_name', 'out_channel_id', 'logo', 'normalized_name',
        )
    )
    represented = set()
    for row in rows:
        try:
            feed_id, channel_id = split_identifier(row.out_channel_id)
        except (TypeError, ValueError):
            continue
        represented.add((feed_id, channel_id))

    synthetic_pk = 0
    feeds = (
        XmltvFeed.objects.filter(diyp_fallback_enabled=True)
        .exclude(snapshot='')
        .order_by('priority', 'pk')
    )
    for feed in feeds:
        try:
            database = _snapshot_database(feed)
            stamp = database.stat().st_mtime_ns
            index = _snapshot_channel_index(str(database), stamp)
        except (OSError, sqlite3.Error, ValueError):
            continue
        channels = {}
        for key, entries in index.items():
            for channel_id, display_name, _alias, logo in entries:
                if not logo or (feed.pk, channel_id) in represented:
                    continue
                row = channels.get(channel_id)
                if row is None:
                    synthetic_pk += 1
                    row = SimpleNamespace(
                        pk=-synthetic_pk,
                        out_name=display_name,
                        out_channel_id=f'{feed.pk}:{channel_id}',
                        logo=logo,
                        _normalized_names=[],
                    )
                    channels[channel_id] = row
                    rows.append(row)
                if key and key not in row._normalized_names:
                    row._normalized_names.append(key)
    return rows


def _fallback_or_empty(epg_names, day, fuzzy=True):
    from .xmltv import fallback_programmes
    return fallback_programmes(epg_names, day, fuzzy=fuzzy)


def resolve(original, standardized, day, *, base, opts=None, config=None):
    """Return the independently matched EPG and logo for a DIYP request."""
    if config is None:
        from .runtime_config import get_config
        config = get_config()
    opts = opts or options(config)
    fuzzy = opts.get('diyp_fuzzy_enabled', True)
    context = {}
    epg_names = epg_name_candidates(original, standardized, opts)
    logo_names = logo_name_candidates(original, standardized)
    channels = Channel.objects.all()

    exact = exact_channel(channels, original)
    logo_channels = [exact] if exact else []
    selected = exact
    records = _channel_epg(exact, day, config, opts) if exact else []
    regex_selected = False

    if not records and exact is None and opts['diyp_regex_enabled']:
        from .channel_regex import lookup
        matches = lookup(original)
        if len(matches) > 1:
            raise ChannelAmbiguous(
                '频道名称命中多个正则，请使用精确 tvg-name / tvg-id 或调整规则。'
            )
        if matches:
            matched = channels.filter(
                pk=matches[0], ineed=1, has_epg=1
            ).first()
            if matched:
                selected = matched
                regex_selected = True
                if matched not in logo_channels:
                    logo_channels.append(matched)
                records = _channel_epg(matched, day, config, opts)

    for name in epg_names:
        if records and selected is not None:
            break
        matched = exact_channel(channels, name)
        if matched and matched not in logo_channels:
            logo_channels.append(matched)
        if matched is None or records or regex_selected:
            continue
        if selected is None:
            selected = matched
        candidate_records = _channel_epg(matched, day, config, opts)
        if candidate_records:
            selected = matched
            records = candidate_records
            break

    if not records and fuzzy:
        for matched in _fuzzy_local_channels(channels, epg_names, opts, context):
            candidate_records = _channel_epg(matched, day, config, opts)
            if candidate_records:
                selected = matched
                records = candidate_records
                if matched not in logo_channels:
                    logo_channels.append(matched)
                break

    fallback = None
    if not records and opts.get('diyp_xmltv_fallback', True):
        fallback = _fallback_or_empty(epg_names, day, fuzzy=fuzzy)
        if fallback:
            records = fallback['records']
    if (
        not records
        and selected is not None
        and selected.ineed == 1
        and selected.has_epg == 1
    ):
        if config.fill_programme_gaps:
            records = Epg.get_single_epg(
                Epg,
                selected,
                day,
                config=config,
                opts=opts,
            )

    if selected is not None:
        display_name = selected.name
    elif fallback:
        display_name = fallback['channel_name']
    else:
        display_name = standardized or original

    xmltv_logo = fallback.get('logo', '') if fallback else ''
    icon = _resolve_icon(
        logo_names, logo_channels, xmltv_logo, base, fuzzy, opts, context,
        exact_channel=exact,
    )
    return {
        'channel': selected,
        'channel_name': display_name,
        'records': records,
        'icon': icon,
    }


def resolve_logo(original, standardized, *, base, opts=None, config=None):
    """Resolve only a channel logo, without querying programme data."""
    if config is None:
        from .runtime_config import get_config
        config = get_config()
    opts = opts or options(config)
    fuzzy = opts.get('diyp_fuzzy_enabled', True)
    context = {}
    names = logo_name_candidates(original, standardized)
    channels = Channel.objects.all()
    exact = exact_channel(channels, original)
    if exact is None and standardized and standardized != original:
        exact = exact_channel(channels, standardized)
    icon, matched = _resolve_icon_result(
        names,
        [exact] if exact else [],
        '',
        base,
        fuzzy,
        opts,
        context,
        exact_channel=exact,
    )
    return {
        'channel': exact,
        'channel_name': exact.name if exact else standardized or original,
        'icon': icon,
        'matched': matched,
    }


def _resolve_icon(
    names, logo_channels, xmltv_logo, base, fuzzy=True, opts=None, context=None,
    exact_channel=None,
):
    return _resolve_icon_result(
        names,
        logo_channels,
        xmltv_logo,
        base,
        fuzzy,
        opts,
        context,
        exact_channel,
    )[0]


def _resolve_icon_result(
    names, logo_channels, xmltv_logo, base, fuzzy=True, opts=None, context=None,
    exact_channel=None,
):
    for name in names:
        icon = _mapping_logo(name, base)
        if icon:
            return icon, True
    if fuzzy:
        icon = _fuzzy_mapping_logo(names, base)
        if icon:
            return icon, True
    if exact_channel is not None:
        icon = _safe_logo(exact_channel.logo, base)
        if icon:
            return icon, True
    for name in names:
        icon = _channel_logo(name, base, context)
        if icon:
            return icon, True
    for name in names:
        icon = _xmltv_catalog_logo([name], base)
        if icon:
            return icon, True
    if fuzzy:
        icon = _fuzzy_channel_logo(names, base, context)
        if icon:
            return icon, True
        icon = _fuzzy_xmltv_catalog_logo(names, base)
        if icon:
            return icon, True
    for channel in logo_channels:
        if channel is None:
            continue
        icon = _safe_logo(channel.logo, base)
        if icon:
            return icon, True
    icon = _safe_logo(xmltv_logo, base)
    if icon:
        return icon, True
    if (opts or {}).get('diyp_default_logo_enabled'):
        return _safe_logo((opts or {}).get('diyp_default_logo', ''), base), False
    return '', False
