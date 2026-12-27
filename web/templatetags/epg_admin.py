import datetime

from django import template
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext as _


register = template.Library()


@register.inclusion_tag('admin/web/epg/date_hierarchy.html')
def epg_date_hierarchy(cl):
    field_name = cl.date_hierarchy
    if not field_name:
        return {'show': False}

    field_generic = field_name + '__'
    year_field = field_name + '__year'
    month_field = field_name + '__month'
    day_field = field_name + '__day'
    year_lookup = cl.params.get(year_field)
    month_lookup = cl.params.get(month_field)
    day_lookup = cl.params.get(day_field)

    def link(filters):
        return cl.get_query_string(filters, [field_generic])

    dates = list(
        cl.queryset.order_by(field_name)
        .values_list(field_name, flat=True)
        .distinct()
    )
    if not dates:
        return {'show': False}

    if not (year_lookup or month_lookup or day_lookup):
        first, last = dates[0], dates[-1]
        if first.year == last.year:
            year_lookup = first.year
            if first.month == last.month:
                month_lookup = first.month

    if year_lookup and month_lookup and day_lookup:
        try:
            day = datetime.date(
                int(year_lookup), int(month_lookup), int(day_lookup)
            )
        except (TypeError, ValueError):
            return {'show': False}
        return {
            'show': True,
            'back': {
                'link': link({
                    year_field: year_lookup,
                    month_field: month_lookup,
                }),
                'title': capfirst(date_format(day, 'YEAR_MONTH_FORMAT')),
            },
            'choices': [
                {'title': capfirst(date_format(day, 'MONTH_DAY_FORMAT'))}
            ],
        }

    if year_lookup and month_lookup:
        days = [
            day for day in dates
            if str(day.year) == str(year_lookup)
            and str(day.month) == str(month_lookup)
        ]
        return {
            'show': True,
            'back': {
                'link': link({year_field: year_lookup}),
                'title': str(year_lookup),
            },
            'choices': [
                {
                    'link': link({
                        year_field: year_lookup,
                        month_field: month_lookup,
                        day_field: day.day,
                    }),
                    'title': capfirst(date_format(day, 'MONTH_DAY_FORMAT')),
                }
                for day in days
            ],
        }

    if year_lookup:
        months = sorted({
            (day.year, day.month)
            for day in dates
            if str(day.year) == str(year_lookup)
        })
        return {
            'show': True,
            'back': {'link': link({}), 'title': _('All dates')},
            'choices': [
                {
                    'link': link({
                        year_field: year_lookup,
                        month_field: month,
                    }),
                    'title': capfirst(date_format(
                        datetime.date(year, month, 1),
                        'YEAR_MONTH_FORMAT',
                    )),
                }
                for year, month in months
            ],
        }

    years = sorted({day.year for day in dates})
    return {
        'show': True,
        'back': None,
        'choices': [
            {
                'link': link({year_field: str(year)}),
                'title': str(year),
            }
            for year in years
        ],
    }
