from django.db import migrations,models


class Migration(migrations.Migration):
    dependencies=[('web','0023_sourceenvironment')]
    operations=[migrations.AlterField(model_name='channel',name='sort',
        field=models.CharField('频道分类',max_length=500,db_index=True)),
        migrations.AlterModelOptions(name='sourceenvironment',
            options={'verbose_name':'环境变量','verbose_name_plural':'环境变量'})]
