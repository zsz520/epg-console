from django.apps import AppConfig


class WebConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "web"
    verbose_name = "EPG 管理"

    def ready(self):
        from django.db.models.signals import post_delete, post_save
        from .models import Channel, LogoMapping, RuntimeConfig
        from .catalog import clear_channel_links
        from .change_history import connect
        from .logo_cache import clear_logo_mapping_cache
        from .runtime_config import clear_config_cache
        post_delete.connect(clear_channel_links, sender=Channel, dispatch_uid='clear-channel-links')
        post_save.connect(
            clear_config_cache,
            sender=RuntimeConfig,
            dispatch_uid='clear-runtime-config-save',
        )
        post_delete.connect(
            clear_config_cache,
            sender=RuntimeConfig,
            dispatch_uid='clear-runtime-config-delete',
        )
        post_save.connect(
            clear_logo_mapping_cache,
            sender=LogoMapping,
            dispatch_uid='clear-logo-mapping-save',
        )
        post_delete.connect(
            clear_logo_mapping_cache,
            sender=LogoMapping,
            dispatch_uid='clear-logo-mapping-delete',
        )
        connect()
