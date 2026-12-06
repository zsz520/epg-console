"""Reject in-flight results after their channel's fetch configuration changes."""
from .models import Channel

FETCH_FIELDS = ('source', 'channel_id', 'ineed', 'has_epg')


class ChannelConfigurationChanged(ValueError):
    pass


def is_current(channel):
    current = Channel.objects.filter(pk=channel.pk).values_list(*FETCH_FIELDS).first()
    return current == tuple(getattr(channel, key) for key in FETCH_FIELDS)


def require_current(channel):
    if not is_current(channel):
        raise ChannelConfigurationChanged('频道来源、来源 ID 或启用状态已变更，旧抓取结果已跳过，请按新配置重新抓取。')
