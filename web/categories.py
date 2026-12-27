"""Shared category navigation for the public website and the administration UI."""
from collections import Counter
from urllib.parse import urlencode
from django.urls import reverse
from .models import Channel
from .channel_categories import names as category_names, matching

PRESETS = [('cctv', '央视', ['央视']), ('satellite', '卫视', ['卫视']),
           ('digital', '数字付费', ['数字付费']), ('overseas', '港澳台 / 海外', ['香港', '澳门', '台湾', '海外'])]


def ordered_names(names, preferred=()):
    """Order visible names without adding categories or changing channel order."""
    from .ordering import GROUPS
    preferred = preferred if isinstance(preferred, (list, tuple)) else ()
    priority = {name: index for index, name in enumerate(dict.fromkeys(
        name for name in preferred if isinstance(name, str)
    ))}
    defaults = {name: index for index, name in enumerate(GROUPS)}
    return sorted(set(names), key=lambda name: (
        (0, priority[name], name) if name in priority
        else (1, defaults.get(name, len(GROUPS)), name)
    ))


def navigation(request):
    from .path_config import active_prefixes
    prefixes = active_prefixes()
    public_base = f"/{prefixes['web_prefix']}/"
    admin_base = f"/{prefixes['admin_prefix']}/"
    if not (request.path.startswith(public_base) or request.path.startswith(admin_base)):
        return {}
    public = request.path.startswith(public_base)
    from .options import request_options
    from .public_access import allowed_categories, filter_channels
    opts = request_options(request)
    allowed = allowed_categories(request, opts) if public else None
    query = Channel.objects.all()
    if public:
        query = filter_channels(query.filter(ineed=1, has_epg=1), request, opts)
    values = list(query.values_list('sort', flat=True))
    counts = Counter(name for value in values for name in category_names(value)
                     if allowed is None or name in allowed)
    names = set(counts)
    if not public or opts['public_show_empty_categories']:
        names.update(('央视', '卫视', '数字付费'))
    if allowed is not None:
        names.intersection_update(allowed)
    selected = (request.resolver_match.kwargs.get('category', '') if request.resolver_match else '') or request.GET.get('category', '')
    active = set(next((groups for key, _, groups in PRESETS if key == selected), ()))
    sort = request.GET.get('sort', request.GET.get('sort__exact', ''))
    if sort:
        active.add(sort)
    base = reverse('public-index') if public else reverse('admin:web_channel_changelist')
    param = 'sort' if public else 'sort__exact'
    items = [{'label': name, 'count': counts[name], 'active': name in active,
              'url': base + '?' + urlencode({param: name})}
             for name in ordered_names(names, opts['category_navigation_order'])]
    return {'category_all_url': base, 'category_all_active': not selected and not sort, 'all_channel_count': len(values),
            'public_categories': items if public else [], 'display_categories': items}


def filter_category(queryset, category='', sort=''):
    if category:
        names = next((names for key, _, names in PRESETS if key == category), [])
        return queryset.filter(matching(names))
    return queryset.filter(matching([sort])) if sort else queryset
