from django import template
from django.contrib.admin.templatetags.admin_list import pagination

register = template.Library()


@register.inclusion_tag('admin/web/channel/pagination.html')
def channel_pagination(cl, position='bottom'):
    return {**pagination(cl), 'position':position, 'page_sizes':cl.epg_page_sizes}
