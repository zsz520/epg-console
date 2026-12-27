from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('web', '0037_logomapping'),
    ]

    operations = [
        migrations.AddField(
            model_name='changeset',
            name='actor',
            field=models.CharField(
                blank=True,
                default='',
                max_length=120,
                verbose_name='操作来源',
            ),
        ),
        migrations.AddField(
            model_name='changeset',
            name='undone_actor',
            field=models.CharField(
                blank=True,
                default='',
                max_length=120,
                verbose_name='撤销来源',
            ),
        ),
    ]
