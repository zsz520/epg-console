from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('web', '0029_api_access_empty_channels'),
    ]

    operations = [
        migrations.AddField(
            model_name='sourceenvironment',
            name='workers',
            field=models.PositiveSmallIntegerField(default=1, verbose_name='并发数'),
        ),
    ]
