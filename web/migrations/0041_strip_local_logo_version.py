from pathlib import Path
import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.db import migrations


HEX_VERSION = re.compile(r'^[0-9a-f]{12}$')


def _local_logo_name(url):
    parts = urlsplit(url)
    if not parts.path.startswith('/logo/'):
        return None
    name = unquote(parts.path.removeprefix('/logo/'))
    if not name or any(char in name for char in '/\\<>:"|?*'):
        return None
    return name


def _strip_version(url):
    if not isinstance(url, str) or not url.strip():
        return url
    parts = urlsplit(url.strip())
    if not parts.path.startswith('/logo/') or not parts.query:
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if not any(key == 'v' for key, _ in pairs):
        return url
    if parts.netloc:
        versions = [value for key, value in pairs if key == 'v']
        if not versions or not all(HEX_VERSION.fullmatch(value) for value in versions):
            return url
        name = _local_logo_name(url)
        if not name:
            return url
        try:
            if not (Path(settings.DATA_DIR) / 'logo' / name).is_file():
                return url
        except OSError:
            return url
    query = urlencode([(key, value) for key, value in pairs if key != 'v'])
    return urlunsplit((
        parts.scheme, parts.netloc, parts.path, query, parts.fragment,
    ))


def strip_local_logo_versions(apps, schema_editor):
    Channel = apps.get_model('web', 'Channel')
    LogoMapping = apps.get_model('web', 'LogoMapping')
    Channel_list = apps.get_model('web', 'Channel_list')
    RuntimeConfig = apps.get_model('web', 'RuntimeConfig')

    for model, field_name in (
        (Channel, 'logo'),
        (LogoMapping, 'logo_url'),
        (Channel_list, 'logo'),
    ):
        changed = []
        for row in (
            model.objects.exclude(**{field_name: ''})
            .only('pk', field_name)
            .iterator()
        ):
            current = getattr(row, field_name)
            value = _strip_version(current)
            if value != current:
                setattr(row, field_name, value)
                changed.append(row)
        if changed:
            model.objects.bulk_update(
                changed, [field_name], batch_size=500
            )

    for row in RuntimeConfig.objects.all().only('pk', 'options').iterator():
        options = row.options if isinstance(row.options, dict) else {}
        current = options.get('diyp_default_logo')
        value = _strip_version(current)
        if value != current:
            row.options = {**options, 'diyp_default_logo': value}
            row.save(update_fields=['options'])


class Migration(migrations.Migration):
    dependencies = [
        ('web', '0040_xmltvfeed_priority'),
    ]

    operations = [
        migrations.RunPython(
            strip_local_logo_versions,
            migrations.RunPython.noop,
        ),
    ]
