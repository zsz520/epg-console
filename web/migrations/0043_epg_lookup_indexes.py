from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('web', '0042_remove_web_api'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='epg',
            index=models.Index(
                fields=['channel_id', 'program_date', 'starttime'],
                name='epg_lookup_channel_day',
            ),
        ),
        migrations.AddIndex(
            model_name='epg',
            index=models.Index(
                fields=['channel_id', 'starttime', 'endtime'],
                name='epg_lookup_channel_time',
            ),
        ),
    ]
