from django import template

from ..pagination import (
    changelist_pagination_payload,
    page_pagination_payload,
)


register = template.Library()


@register.inclusion_tag('partials/pagination.html', takes_context=True)
def management_pagination(
    context, page, label='条', position='', extra_class='',
):
    return page_pagination_payload(
        context['request'], page,
        label=label, position=position, extra_class=extra_class,
    )


@register.inclusion_tag('partials/pagination.html', takes_context=True)
def management_changelist_pagination(
    context, cl, label='条', position='bottom', extra_class='',
):
    request = context.get('request') or getattr(cl, 'request', None)
    return changelist_pagination_payload(
        request, cl,
        label=label, position=position, extra_class=extra_class,
    )
