from django.db import migrations


def remove_list_per_page(apps, schema_editor):
    RuntimeConfig = apps.get_model('web', 'RuntimeConfig')
    for config in RuntimeConfig.objects.all():
        options = dict(config.options or {})
        if 'list_per_page' not in options:
            continue
        options.pop('list_per_page')
        config.options = options
        config.save(update_fields=['options'])


class Migration(migrations.Migration):
    dependencies = [
        ('web', '0038_changeset_actor'),
    ]

    operations = [
        migrations.RunPython(remove_list_per_page, migrations.RunPython.noop),
    ]
