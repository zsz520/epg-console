"""Ordered category names; existing single-category values remain valid."""
from django.core.exceptions import ValidationError
from django.db.models import Q


def names(value):
    values=value if isinstance(value,(list,tuple)) else str(value or '').split('|')
    return list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))


def serialize(value):
    selected=names(value)
    if len(selected)>10 or any(len(name)>50 or '|' in name or '\n' in name or '\r' in name for name in selected):
        raise ValidationError('最多选择 10 个分类，每个名称最多 50 字，不能包含竖线或换行。')
    result='|'.join(selected)
    if len(result)>500:raise ValidationError('分类名称合计最多 500 字。')
    return result


def matching(values):
    query=Q(pk__in=[])
    for name in names(values):
        query |= Q(sort=name)|Q(sort__startswith=name+'|')|Q(sort__endswith='|'+name)|Q(sort__contains='|'+name+'|')
    return query


def all_names():
    from .models import Channel
    return sorted({name for value in Channel.objects.values_list('sort',flat=True) for name in names(value)})
