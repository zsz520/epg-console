"""Shared pagination defaults and helpers for console pages and admin lists."""
from django.core.paginator import Paginator


DEFAULT_PAGE_SIZE = 50
PAGE_SIZE_OPTIONS = (25, 50, 100, 200, 500)
WORKSPACE_COPY = {
    'channel': (
        '频道列表',
        '集中维护频道名称、来源、分组和节目状态。',
    ),
    'channel_list': (
        '频道来源整理表',
        '浏览各来源频道，并把需要加入本地频道的条目批量新增或合并。',
    ),
    'xmltvfeed': (
        'XML 来源',
        '维护 XMLTV 下载地址、更新计划和 DIYP 兜底优先级。',
    ),
    'epg': (
        '节目列表',
        '检索已入库节目，可按日期、来源和频道快速定位。',
    ),
    'crawl_log': (
        '抓取日志',
        '查看来源抓取与任务执行记录，按级别和内容筛选。',
    ),
    'task': (
        '后台任务',
        '查看任务状态、执行结果和来源范围。',
    ),
    'apiaccesskey': (
        '接口密钥',
        '管理 API 访问密钥、权限范围和使用记录。',
    ),
    'user': (
        '用户管理',
        '管理后台账号、权限与登录状态。',
    ),
    'group': (
        '权限分组',
        '配置后台角色及对应模块权限。',
    ),
}


def requested_page_size(request, *, default=DEFAULT_PAGE_SIZE, options=PAGE_SIZE_OPTIONS):
    raw = (request.GET.get('per_page') or '').strip()
    try:
        value = int(raw) if raw else int(default)
    except (TypeError, ValueError):
        value = int(default)
    return value if value in options else int(default)


def paginate(request, queryset, *, default=DEFAULT_PAGE_SIZE, options=PAGE_SIZE_OPTIONS):
    size = requested_page_size(request, default=default, options=options)
    return Paginator(queryset, size).get_page(request.GET.get('page'))


def _url(request, *, drop=(), **updates):
    params = request.GET.copy()
    for key in drop:
        params.pop(key, None)
    for key, value in updates.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = str(value)
    query = params.urlencode()
    return f'{request.path}?{query}' if query else request.path


def same_page_url(request, *, drop=(), fragment='', **updates):
    """Build a return URL for a filtered console page."""
    return _url(request, drop=drop, **updates) + fragment


def _payload(
    request, *, paginator, number, total, page_size,
    label='条', position='', extra_class='', show_all_url='', cl=None,
    page_param='page',
):
    number = max(1, int(number or 1))
    num_pages = max(1, int(getattr(paginator, 'num_pages', 1) or 1))
    page_keys = {'page', 'p'} if page_param == 'p' else {page_param}
    page_drop = ('all', 'per_page', *page_keys)
    page_links = []
    if paginator is not None and num_pages > 1:
        ellipsis = getattr(paginator, 'ELLIPSIS', None)
        for item in paginator.get_elided_page_range(
            number, on_each_side=2, on_ends=1
        ):
            if ellipsis is not None and item == ellipsis:
                page_links.append({'ellipsis': True})
            else:
                page_links.append({
                    'number': item,
                    'current': item == number,
                    'url': _url(
                        request, drop=page_drop,
                        **{page_param: item, 'per_page': page_size},
                    ),
                })
    page_sizes = [{
        'size': size,
        'active': size == page_size,
        'url': _url(
            request, drop=('all', *page_keys),
            per_page=size,
        ),
    } for size in PAGE_SIZE_OPTIONS]
    return {
        'cl': cl,
        'total': total,
        'label': label,
        'position': position,
        'extra_class': extra_class,
        'number': number,
        'num_pages': num_pages,
        'has_previous': number > 1,
        'has_next': number < num_pages,
        'first_url': _url(
            request, drop=page_drop,
            **{page_param: 1, 'per_page': page_size},
        ),
        'previous_url': _url(
            request, drop=page_drop,
            **{page_param: number - 1, 'per_page': page_size},
        ),
        'next_url': _url(
            request, drop=page_drop,
            **{page_param: number + 1, 'per_page': page_size},
        ),
        'last_url': _url(
            request, drop=page_drop,
            **{page_param: num_pages, 'per_page': page_size},
        ),
        'page_links': page_links,
        'page_sizes': page_sizes,
        'show_all_url': show_all_url,
    }


def page_pagination_payload(
    request, page, *, label='条', position='', extra_class='',
):
    paginator = page.paginator
    return _payload(
        request,
        paginator=paginator,
        number=page.number,
        total=paginator.count,
        page_size=paginator.per_page,
        label=label,
        position=position,
        extra_class=extra_class,
    )


def changelist_pagination_payload(
    request, cl, *, label='条', position='bottom', extra_class='',
):
    paginator = getattr(cl, 'paginator', None)
    show_all_url = ''
    if (
        getattr(cl, 'can_show_all', False)
        and not getattr(cl, 'show_all', False)
        and getattr(cl, 'multi_page', False)
    ):
        show_all_url = cl.get_query_string({'all': ''})
    return _payload(
        request,
        paginator=paginator,
        number=getattr(cl, 'page_num', 1),
        total=getattr(cl, 'result_count', 0),
        page_size=getattr(cl, 'list_per_page', DEFAULT_PAGE_SIZE),
        label=label,
        position=position,
        extra_class=extra_class,
        show_all_url=show_all_url,
        cl=cl,
        page_param='p',
    )


class PaginationAdminMixin:
    """Apply the shared page-size selector to Django admin change lists."""

    list_per_page = DEFAULT_PAGE_SIZE
    pagination_ignored_lookup_params = ('per_page',)

    def changelist_view(self, request, extra_context=None):
        context = dict(extra_context or {})
        model_name = self.model._meta.model_name
        title, subtitle = WORKSPACE_COPY.get(
            model_name,
            (
                self.model._meta.verbose_name_plural,
                '统一维护当前模块的数据、筛选与批量操作。',
            ),
        )
        context.setdefault('title', title)
        context.setdefault('workspace_title', title)
        context.setdefault('workspace_subtitle', subtitle)
        return super().changelist_view(request, context)

    def get_changelist(self, request, **kwargs):
        base = super().get_changelist(request, **kwargs)
        model_admin = self

        class PaginatedChangeList(base):
            def __init__(self, *args, **kwargs):
                values = list(args)
                request = values[0]
                if 'page' in request.GET:
                    params = request.GET.copy()
                    if 'p' not in params:
                        params['p'] = params['page']
                    params.pop('page', None)
                    request.GET = params
                if len(values) > 8:
                    values[8] = requested_page_size(request)
                super().__init__(*values, **kwargs)

            def get_filters_params(self, params=None):
                values = super().get_filters_params(params)
                ignored = {'page', *model_admin.pagination_ignored_lookup_params}
                for key in ignored:
                    values.pop(key, None)
                return values

        return PaginatedChangeList
