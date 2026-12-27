from django.db import migrations


REMOVED_OPTIONS = (
    'web_api_enabled',
    'web_rate_limit_enabled',
    'web_rate_limit_per_minute',
    'web_key_required',
)


def remove_legacy_web_api(apps, schema_editor):
    RuntimeConfig = apps.get_model('web', 'RuntimeConfig')
    ApiRateBucket = apps.get_model('web', 'ApiRateBucket')
    for config in RuntimeConfig.objects.all().iterator():
        options = dict(config.options or {})
        cleaned = {key: value for key, value in options.items() if key not in REMOVED_OPTIONS}
        if cleaned != options:
            RuntimeConfig.objects.filter(pk=config.pk).update(options=cleaned)
    ApiRateBucket.objects.filter(scope='web').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('web', '0041_strip_local_logo_version'),
    ]

    operations = [
        migrations.RunPython(remove_legacy_web_api, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='apiaccesskey',
            name='allow_web',
        ),
    ]
