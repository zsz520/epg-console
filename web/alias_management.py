"""Central editor for every channel's DIYP alias regular expression."""
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect
from django.template.response import TemplateResponse

from .channel_regex import validate_pattern
from .models import Channel
from .ordering import ordered_channels
from .options import options
from .pagination import paginate

REGEX_FILTERS = [
    ('', '全部正则状态'),
    ('configured', '已配置正则'),
    ('empty', '未配置正则'),
]
STATE_FILTERS = [
    ('', '全部启用状态'),
    ('active', '启用且有节目表'),
    ('enabled', '已启用'),
    ('disabled', '已停用'),
    ('no_epg', '无节目表'),
]
REGEX_FILTER_KEYS = {key for key, _label in REGEX_FILTERS if key}
STATE_FILTER_KEYS = {key for key, _label in STATE_FILTERS if key}


def validate_alias_pattern(value):
    value = (value or '').strip()
    if len(value) > 100:
        raise ValidationError('本频道正则最多 100 字。')
    validate_pattern(value)
    return value


def _search_text(channel, pattern=''):
    return ' '.join((
        channel.name or '',
        channel.tvg_name or '',
        channel.tvg_id or '',
        channel.sort or '',
        pattern or '',
    )).casefold()


def _rows(channels, patterns=None, errors=None):
    patterns = patterns or {}
    errors = errors or {}
    rows = []
    for channel in channels:
        current = (channel.patten or '').strip()
        value = patterns.get(channel.pk, current) if patterns else current
        groups = list(channel.category_names)
        rows.append({
            'channel': channel,
            'pattern': value,
            'error': errors.get(channel.pk, ''),
            'configured': bool(current),
            'enabled': channel.ineed == 1,
            'has_epg': channel.has_epg == 1,
            'active': channel.ineed == 1 and channel.has_epg == 1,
            'group_label': '、'.join(groups) if groups else '未分组',
            'search': _search_text(channel, value),
        })
    return rows


def center(site, request):
    site.require(request, 'web.view_channel')
    channels = list(ordered_channels(Channel.objects.all()))
    from .categories import ordered_names
    group_names = set()
    has_ungrouped = False
    for channel in channels:
        names = channel.category_names
        if names:
            group_names.update(names)
        else:
            has_ungrouped = True
    group_options = [('', '全部分组')]
    group_options.extend((name, name) for name in ordered_names(group_names))
    if has_ungrouped:
        group_options.append(('__ungrouped__', '未分组'))
    allowed_groups = {key for key, _label in group_options}
    query = request.GET.get('q', '').strip()[:100]
    group = request.GET.get('group', '').strip()[:50]
    if group not in allowed_groups:
        group = ''
    regex_filter = request.GET.get('regex', '').strip()
    if regex_filter not in REGEX_FILTER_KEYS:
        regex_filter = ''
    state_filter = request.GET.get('state', '').strip()
    if state_filter not in STATE_FILTER_KEYS:
        state_filter = ''
    filtered = []
    for channel in channels:
        names = channel.category_names
        if group:
            if group == '__ungrouped__':
                if names:
                    continue
            elif group not in names:
                continue
        pattern = (channel.patten or '').strip()
        configured = bool(pattern)
        if regex_filter == 'configured' and not configured:
            continue
        if regex_filter == 'empty' and configured:
            continue
        enabled = channel.ineed == 1
        has_epg = channel.has_epg == 1
        if state_filter == 'active' and not (enabled and has_epg):
            continue
        if state_filter == 'enabled' and not enabled:
            continue
        if state_filter == 'disabled' and enabled:
            continue
        if state_filter == 'no_epg' and has_epg:
            continue
        if query and query.casefold() not in _search_text(channel, pattern):
            continue
        filtered.append(channel)
    page_obj = paginate(request, filtered)
    page_channels = list(page_obj.object_list)
    errors = {}
    posted = None
    if request.method == 'POST':
        site.require(request, 'web.change_channel')
        posted = {}
        for channel in page_channels:
            key = f'pattern_{channel.pk}'
            value = request.POST.get(key)
            if value is None:
                continue
            value = value.strip()
            posted[channel.pk] = value
            try:
                validate_alias_pattern(value)
            except ValidationError as exc:
                errors[channel.pk] = '；'.join(exc.messages)
        if errors:
            messages.error(
                request,
                f'有 {len(errors)} 个频道的本频道正则语法错误，未保存任何修改。',
            )
        else:
            changed = 0
            with transaction.atomic():
                for channel in page_channels:
                    if channel.pk not in posted:
                        continue
                    value = posted[channel.pk]
                    if value != (channel.patten or '').strip():
                        channel.patten = value
                        channel.save(update_fields=['patten'])
                        changed += 1
            if changed:
                messages.success(request, f'已更新 {changed} 个频道的本频道正则。')
            else:
                messages.info(request, '没有需要保存的修改。')
            return redirect(request.get_full_path())

    rows = _rows(page_channels, posted, errors)
    current_rows = _rows(channels)
    form_params = request.GET.copy()
    form_params['per_page'] = str(page_obj.paginator.per_page)
    if form_params.get('page') in (None, '', '1'):
        form_params.pop('page', None)
    form_query = form_params.urlencode()
    form_action = request.path + (f'?{form_query}' if form_query else '')
    opts = options()
    return TemplateResponse(request, 'console/channel_aliases.html', {
        **site.each_context(request),
        'title': '别名管理',
        'page': page_obj,
        'rows': rows,
        'total': len(channels),
        'filtered_count': len(filtered),
        'query': query,
        'group': group,
        'regex_filter': regex_filter,
        'state_filter': state_filter,
        'form_action': form_action,
        'configured_count': sum(row['configured'] for row in current_rows),
        'active_count': sum(row['active'] for row in current_rows),
        'error_count': len(errors),
        'regex_enabled': opts.get('diyp_regex_enabled', True),
        'fuzzy_enabled': opts.get('diyp_fuzzy_enabled', True),
        'can_change': request.user.has_perm('web.change_channel'),
        'group_options': group_options,
        'regex_filter_options': REGEX_FILTERS,
        'state_filter_options': STATE_FILTERS,
    })
