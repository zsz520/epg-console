"""Shared category navigation for the public website and the administration UI."""
from collections import Counter
from urllib.parse import urlencode
from django.urls import reverse
from .models import Channel
from .channel_categories import names as category_names, matching

PRESETS = [('cctv', '央视', ['央视']), ('satellite', '卫视', ['卫视']),
           ('digital', '数字付费', ['数字付费']), ('overseas', '港澳台 / 海外', ['香港', '澳门', '台湾', '海外'])]


def navigation(request):
    if not (request.path in ('/', '/api/web/') or request.path.startswith(('/category/', '/channel/', '/admin/'))):
        return {}
    public = not request.path.startswith('/admin/')
    query = Channel.objects.all()
    if public:
        query = query.filter(ineed=1, has_epg=1)
    values=list(query.values_list('sort', flat=True))
    counts = Counter(name for value in values for name in category_names(value))
    fixed = {x for _, _, names in PRESETS for x in names}
    items = []
    selected_key = (request.resolver_match.kwargs.get('category', '') if request.resolver_match else '') or request.GET.get('category', '')
    selected_sort = request.GET.get('sort', request.GET.get('sort__exact', ''))
    from .options import options
    show_empty=not public or options()['public_show_empty_categories']
    for key, label, names in PRESETS:
        count=sum(bool(set(category_names(value)) & set(names)) for value in values)
        if not show_empty and not count:continue
        url = '/category/' + key + '/' if public else reverse('admin:web_channel_changelist') + '?' + urlencode({'category': key})
        items.append({'key': key, 'label': label, 'count': count, 'url': url, 'active': key == selected_key})
    local = [{'label': name, 'count': counts[name], 'active': selected_sort == name, 'url': ('/?' if public else reverse('admin:web_channel_changelist') + '?') + urlencode({'sort': name} if public else {'sort__exact': name})}
             for name in sorted(counts) if name not in fixed]
    from .ordering import GROUPS
    public_names=set(counts)
    if show_empty:
        public_names.update(('央视','卫视','数字付费'))
    ordered_names=sorted(public_names,key=lambda name:(GROUPS.index(name) if name in GROUPS else len(GROUPS),name))
    public_items=[{'label':name,'count':counts[name],'url':'/?'+urlencode({'sort':name}),
                   'active':selected_sort==name or any(key==selected_key and name in names for key,_,names in PRESETS)}
                  for name in ordered_names]
    admin_items=[{'label':name,'count':counts[name],
                  'url':reverse('admin:web_channel_changelist')+'?'+urlencode({'sort__exact':name}),
                  'active':selected_sort==name or any(key==selected_key and name in names for key,_,names in PRESETS)}
                 for name in ordered_names]
    return {'category_navigation': items, 'local_categories': local, 'category_all_active': not selected_key and not selected_sort,
            'all_channel_count': len(values),'public_categories':public_items,
            'display_categories':public_items if public else admin_items}


def filter_category(queryset, category='', sort=''):
    if category:
        names = next((names for key, _, names in PRESETS if key == category), [])
        return queryset.filter(matching(names))
    return queryset.filter(matching([sort])) if sort else queryset
