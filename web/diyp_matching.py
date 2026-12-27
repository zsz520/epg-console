"""DIYP channel, programme and logo resolution.

EPG and logo matching are intentionally independent. A player can request a
format-specific name such as ``北京卫视4K`` while using the ordinary channel's
programmes and a dedicated 4K logo. XMLTV snapshots provide a read-only
fallback when no enabled local channel has programmes for the requested day.
"""
import datetime
import sqlite3
from types import SimpleNamespace
from urllib.parse import urljoin

from django.db.models import Q

from .catalog import (
    fuzzy_key_match,
    generic_channel_conflict,
    name_key,
)
from .models import Channel, Channel_list, Epg, LogoMapping, XmltvFeed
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
    ordered = channels.order_by('-ineed', '-has_epg', 'pk')
    return (
        ordered.filter(tvg_name=name).first()
        or ordered.filter(tvg_id=name).first()
        or ordered.filter(name=name).first()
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


def _fuzzy_local_channels(channels, names, opts):
    if not opts.get('diyp_fuzzy_enabled', True):
        return []
    rows = list(
        channels.filter(ineed=1, has_epg=1)
        .defer(
            'logo', 'channel_id', 'last_program_date',
            'last_crawl_dt', 'create_dt', 'descr', 'remark', 'patten',
        )
    )
    return _fuzzy_rows(
        names,
        rows,
        lambda row: (row.name, row.tvg_name),
        lambda row: (-int(bool(row.ineed)), -int(bool(row.has_epg))),
        prefix_only=True,
    )


def _channel_epg(channel, day):
    if channel is None or channel.ineed != 1 or channel.has_epg != 1:
        return []
    from django.utils import timezone
    from .public_status import real_programmes
    from .runtime_config import get_config

    query = Q(program_date=day)
    if get_config().split_midnight and day > datetime.date.min:
        midnight = timezone.make_aware(
            datetime.datetime.combine(day, datetime.time.min)
        )
        query |= Q(starttime__lt=midnight, endtime__gt=midnight)
    if not real_programmes().filter(
        channel_id=str(channel.pk)
    ).filter(query).exists():
        return []
    return Epg.get_single_epg(Epg, channel, day)


def _safe_logo(value, base):
    if not value or not isinstance(value, str):
        return ''
    try:
        return readable_url(validate_url(urljoin(base, value.strip())))
    except ValueError:
        return ''


def _channel_logo(name, base):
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
    row = LogoMapping.objects.filter(
        normalized_name=name_key(name)
    ).first()
    return _safe_logo(row.logo_url, base) if row else ''


def _fuzzy_mapping_logo(names, base):
    rows = list(LogoMapping.objects.exclude(logo_url=''))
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


def _fuzzy_channel_logo(names, base):
    rows = list(
        Channel.objects.exclude(Q(logo__isnull=True) | Q(logo=''))
    )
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


def resolve(original, standardized, day, *, base, opts=None):
    """Return the independently matched EPG and logo for a DIYP request."""
    opts = opts or options()
    fuzzy = opts.get('diyp_fuzzy_enabled', True)
    epg_names = epg_name_candidates(original, standardized, opts)
    logo_names = logo_name_candidates(original, standardized)
    channels = Channel.objects.all()

    exact = exact_channel(channels, original)
    logo_channels = [exact] if exact else []
    selected = exact
    records = _channel_epg(exact, day) if exact else []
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
                records = _channel_epg(matched, day)

    for name in epg_names:
        matched = exact_channel(channels, name)
        if matched and matched not in logo_channels:
            logo_channels.append(matched)
        if matched is None or records or regex_selected:
            continue
        if selected is None:
            selected = matched
        candidate_records = _channel_epg(matched, day)
        if candidate_records:
            selected = matched
            records = candidate_records
            break

    if not records and fuzzy:
        for matched in _fuzzy_local_channels(channels, epg_names, opts):
            candidate_records = _channel_epg(matched, day)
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
        from .runtime_config import get_config
        if get_config().fill_programme_gaps:
            records = Epg.get_single_epg(Epg, selected, day)

    if selected is not None:
        display_name = selected.name
    elif fallback:
        display_name = fallback['channel_name']
    else:
        display_name = standardized or original

    xmltv_logo = fallback.get('logo', '') if fallback else ''
    icon = _resolve_icon(
        logo_names, logo_channels, xmltv_logo, base, fuzzy, opts,
    )
    return {
        'channel': selected,
        'channel_name': display_name,
        'records': records,
        'icon': icon,
    }


def _resolve_icon(names, logo_channels, xmltv_logo, base, fuzzy=True, opts=None):
    for name in names:
        icon = _mapping_logo(name, base)
        if icon:
            return icon
    if fuzzy:
        icon = _fuzzy_mapping_logo(names, base)
        if icon:
            return icon
    for name in names:
        icon = _channel_logo(name, base)
        if icon:
            return icon
    for name in names:
        icon = _xmltv_catalog_logo([name], base)
        if icon:
            return icon
    if fuzzy:
        icon = _fuzzy_channel_logo(names, base)
        if icon:
            return icon
        icon = _fuzzy_xmltv_catalog_logo(names, base)
        if icon:
            return icon
    for channel in logo_channels:
        if channel is None:
            continue
        icon = _safe_logo(channel.logo, base)
        if icon:
            return icon
    icon = _safe_logo(xmltv_logo, base)
    if icon:
        return icon
    if (opts or {}).get('diyp_default_logo_enabled'):
        return _safe_logo((opts or {}).get('diyp_default_logo', ''), base)
    return ''
