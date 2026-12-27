"""Drag-order XMLTV fallback sources while preserving hidden source slots."""
import hashlib
import json

from django.core import signing

from .models import XmltvFeed


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def ordered_rows():
    return list(
        XmltvFeed.objects.order_by('priority', 'pk').values_list('pk', 'priority')
    )


def token(user, ids, rows=None):
    return signing.dumps({
        'user': user.pk,
        'ids': list(ids),
        'revision': fingerprint(ordered_rows() if rows is None else rows),
    }, salt='xmltv-order')


def reorder(user, signed, ids):
    from django.db import transaction

    if not isinstance(signed, str):
        raise ValueError('排序凭证无效，请刷新页面。')
    data = signing.loads(signed, salt='xmltv-order', max_age=3600)
    if (
        data.get('user') != user.pk
        or not isinstance(ids, list)
        or any(type(pk) is not int for pk in ids)
    ):
        raise ValueError('排序请求无效，请刷新页面。')
    before = data.get('ids')
    if (
        not isinstance(before, list)
        or len(ids) != len(before)
        or len(set(ids)) != len(ids)
        or set(ids) != set(before)
    ):
        raise ValueError('排序来源与当前页面不一致，请刷新页面。')
    with transaction.atomic():
        feeds = list(
            XmltvFeed.objects.select_for_update().order_by('priority', 'pk')
        )
        rows = [(feed.pk, feed.priority) for feed in feeds]
        if fingerprint(rows) != data.get('revision'):
            raise ValueError('XMLTV 来源顺序已变化，请刷新后重试。')
        visible = set(before)
        targets = iter(ids)
        lookup = {feed.pk: feed for feed in feeds}
        arranged = [
            lookup[next(targets)] if feed.pk in visible else feed
            for feed in feeds
        ]
        for index, feed in enumerate(arranged, 1):
            feed.priority = index * 10
        XmltvFeed.objects.bulk_update(arranged, ['priority'])
        priorities = {str(feed.pk): feed.priority for feed in arranged}
        return token(
            user, ids, [(feed.pk, feed.priority) for feed in arranged]
        ), priorities
