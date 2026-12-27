from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('web', '0039_remove_list_per_page_option'),
    ]

    operations = [
        migrations.AddField(
            model_name='xmltvfeed',
            name='priority',
            field=models.PositiveIntegerField(
                default=100,
                help_text='数值越小越优先；相同值按创建顺序。只影响 DIYP 的 XMLTV 兜底顺序。',
                verbose_name='兜底优先级',
            ),
        ),
        migrations.AlterModelOptions(
            name='xmltvfeed',
            options={
                'ordering': ['priority', 'pk'],
                'verbose_name': 'XMLTV 来源',
                'verbose_name_plural': 'XMLTV 来源',
            },
        ),
    ]
