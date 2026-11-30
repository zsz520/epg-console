from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('web', '0027_xmltv_feed_schedules')]

    operations = [
        migrations.AddField(
            model_name='xmltvfeed',
            name='github_acceleration_enabled',
            field=models.BooleanField(default=False, verbose_name='启用 GitHub 加速重试'),
        ),
        migrations.AddField(
            model_name='xmltvfeed',
            name='github_accelerators',
            field=models.TextField(blank=True, default='', verbose_name='GitHub 加速地址'),
        ),
    ]
