"""Request-scoped visibility for the public HTML pages, separate from exports."""
from django.db.models import Q
from django.http import Http404
from django.utils.cache import patch_vary_headers

from .channel_categories import matching


def is_administrator(request):
    user = getattr(request, 'user', None)
    return bool(user and user.is_authenticated and user.is_active
                and (user.is_staff or user.is_superuser))


def allowed_categories(request, opts=None):
    if not hasattr(request, '_public_category_scope'):
        if opts is None:
            from .options import request_options
            opts = request_options(request)
        configured = opts['public_visible_categories']
        if is_administrator(request) or configured is None:
            scope = None
        elif isinstance(configured, (list, tuple)):
            scope = frozenset(name for name in configured if isinstance(name, str))
        else:
            scope = frozenset()
        request._public_category_scope = scope
    return request._public_category_scope


def visible_names(names, request):
    allowed = allowed_categories(request)
    return [name for name in names if allowed is None or name in allowed]


def filter_channels(queryset, request, opts=None):
    allowed = allowed_categories(request, opts)
    if allowed is None:
        return queryset
    condition = matching([name for name in allowed if name])
    if '' in allowed:
        condition |= Q(sort='')
    return queryset.filter(condition)


def filter_category(queryset, request, category='', sort=''):
    from .categories import PRESETS, filter_category as unrestricted_filter
    allowed = allowed_categories(request)
    if allowed is None:
        return unrestricted_filter(queryset, category, sort)
    if category:
        names = next((names for key, _, names in PRESETS if key == category), [])
        selected = [name for name in names if name in allowed]
        if not selected:
            raise Http404('此分组未开放')
        return queryset.filter(matching(selected))
    if sort and sort not in allowed:
        raise Http404('此分组未开放')
    return unrestricted_filter(queryset, sort=sort)


def private_response(response):
    response['Cache-Control'] = 'private, no-store'
    patch_vary_headers(response, ('Cookie',))
    return response
