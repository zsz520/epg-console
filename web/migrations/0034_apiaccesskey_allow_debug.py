from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('web', '0033_alter_task_kind'),
    ]

    operations = [
        migrations.AddField(
            model_name='apiaccesskey',
            name='allow_debug',
            field=models.BooleanField(
                default=False,
                help_text='仅允许读取诊断数据；不授予抓取、修改设置或读取密钥值的权限。',
                verbose_name='允许 AI 调试 API',
            ),
        ),
    ]
