from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ('web', '0043_epg_lookup_indexes'),
    ]

    operations = [
        migrations.CreateModel(
            name='PublicAccessStat',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID',
                    ),
                ),
                (
                    'day',
                    models.DateField(
                        db_index=True,
                        default=django.utils.timezone.localdate,
                    ),
                ),
                (
                    'endpoint',
                    models.CharField(
                        choices=[
                            ('diyp', 'DIYP 节目单'),
                            ('icon', '台标查询'),
                        ],
                        db_index=True,
                        max_length=12,
                    ),
                ),
                (
                    'channel_id',
                    models.PositiveBigIntegerField(db_index=True, default=0),
                ),
                (
                    'request_date',
                    models.DateField(
                        db_index=True,
                        default=django.utils.timezone.localdate,
                    ),
                ),
                ('hit', models.BooleanField(db_index=True, default=False)),
                (
                    'status',
                    models.PositiveSmallIntegerField(db_index=True, default=200),
                ),
                ('request_count', models.PositiveIntegerField(default=0)),
                ('duration_total_ms', models.BigIntegerField(default=0)),
                ('duration_max_ms', models.PositiveIntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': '公开接口统计',
                'verbose_name_plural': '公开接口统计',
                'ordering': ['-day', '-request_count', 'endpoint', 'channel_id'],
                'constraints': [
                    models.UniqueConstraint(
                        fields=[
                            'day', 'endpoint', 'channel_id', 'request_date',
                            'hit', 'status',
                        ],
                        name='unique_public_access_stat',
                    ),
                ],
            },
        ),
    ]
