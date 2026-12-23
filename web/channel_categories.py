"""Ordered category names; existing single-category values remain valid."""
import re

from django.core.exceptions import ValidationError
from django.db.models import Q


def names(value):
    values=value if isinstance(value,(list,tuple,set,frozenset)) else str(value or '').split('|')
    return list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))


def serialize(value):
    selected=names(value)
    if len(selected)>10 or any(len(name)>50 or '|' in name or '\n' in name or '\r' in name for name in selected):
        raise ValidationError('最多选择 10 个分类，每个名称最多 50 字，不能包含竖线或换行。')
    result='|'.join(selected)
    if len(result)>500:raise ValidationError('分类名称合计最多 500 字。')
    return result


def matching(values):
    # SQLite LIKE folds ASCII case, even for supposedly exact token boundaries.
    # One escaped alternation also avoids four SQL clauses per allowed group.
    selected = [re.escape(name) for name in names(values) if '|' not in name]
    if not selected:
        return Q(pk__in=[])
    return Q(sort__regex=r'(?:^|\|)(?:' + '|'.join(selected) + r')(?:\||$)')


def all_names():
    from .models import Channel
    return sorted({name for value in Channel.objects.values_list('sort',flat=True) for name in names(value)})
