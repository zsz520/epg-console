from django.apps import AppConfig


class WebConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "web"
    verbose_name = "EPG 管理"

    def ready(self):
        from django.db.models.signals import post_delete
        from .models import Channel
        from .catalog import clear_channel_links
        from .change_history import connect
        post_delete.connect(clear_channel_links, sender=Channel, dispatch_uid='clear-channel-links')
        connect()
