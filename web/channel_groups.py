"""Confirmed category changes for a fixed selection of management channels."""
from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from .forms import CategoryField, GroupInput
from .channel_categories import names, serialize
from .models import Channel

SALT = 'channel-bulk-groups-v1'
LIMIT = 1000


class GroupForm(forms.Form):
    mode = forms.ChoiceField(label='修改方式', choices=(
        ('replace', '替换原分组'), ('append', '保留原分组并追加')))
    sort = CategoryField(
        label='频道分类', max_length=500, required=True, widget=GroupInput(),
        help_text='可多选或新建；在弹窗中拖动或使用上移／下移调整标签顺序，第一个分类决定频道的排序分组。',
    )


def snapshot(rows):
    return [[row.pk, row.sort] for row in rows]


def token_for(rows, user):
    return signing.dumps({'rows': snapshot(rows), 'user': user.pk}, salt=SALT, compress=True)


def load(token, user):
    data = signing.loads(token, salt=SALT, max_age=1800)
    if data.get('user') != user.pk:
        raise ValidationError('确认与当前账号不符，请重新选择频道。')
    selected = data.get('rows', [])
    if not selected or len(selected) > LIMIT:
        raise ValidationError('无效的频道选择。')
    rows = list(Channel.objects.filter(pk__in=[row[0] for row in selected]).order_by('pk'))
    if snapshot(rows) != selected:
        raise ValidationError('频道已删除或分组已发生变化，请重新选择。')
    return rows


def apply(token, user, values):
    if not user.has_perm('web.change_channel'):
        raise PermissionDenied
    with transaction.atomic():
        rows = load(token, user)
        from .change_history import bulk_change
        from copy import copy
        before = [copy(row) for row in rows]
        for row in rows:
            row.sort = serialize(names(row.sort) + names(values['sort'])) if values['mode'] == 'append' else values['sort']
        bulk_change(before, ['sort'], lambda: Channel.objects.bulk_update(rows, ['sort']))
        if user.has_perm('web.add_task'):
            from .tasks import enqueue
            transaction.on_commit(lambda: enqueue('xml', user=user), robust=True)
    return len(rows)
