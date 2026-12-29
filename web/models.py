# -*- coding:utf-8 -*-
from django.db import models, transaction
from django.conf import settings
from django.db.models import Q
from dateutil import tz
import datetime
from django.utils import timezone

tz_sh = tz.gettz("Asia/Shanghai")

class WebAccessLog(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    method = models.CharField(max_length=12)
    path = models.CharField(max_length=500)
    status = models.PositiveSmallIntegerField(db_index=True)
    duration_ms = models.PositiveIntegerField(default=0)
    ip = models.GenericIPAddressField(null=True, blank=True)
    username = models.CharField(max_length=150, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)

    class Meta:
        verbose_name = '网页访问日志'
        verbose_name_plural = '网页访问日志'
        ordering = ['-created_at', '-pk']


class PublicAccessStat(models.Model):
    ENDPOINTS = [
        ('diyp', 'DIYP 节目单'),
        ('icon', '台标查询'),
    ]

    day = models.DateField(default=timezone.localdate, db_index=True)
    endpoint = models.CharField(max_length=12, choices=ENDPOINTS, db_index=True)
    channel_id = models.PositiveBigIntegerField(default=0, db_index=True)
    request_date = models.DateField(default=timezone.localdate, db_index=True)
    hit = models.BooleanField(default=False, db_index=True)
    status = models.PositiveSmallIntegerField(default=200, db_index=True)
    request_count = models.PositiveIntegerField(default=0)
    duration_total_ms = models.BigIntegerField(default=0)
    duration_max_ms = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '公开接口统计'
        verbose_name_plural = '公开接口统计'
        ordering = ['-day', '-request_count', 'endpoint', 'channel_id']
        constraints = [
            models.UniqueConstraint(
                fields=[
                    'day', 'endpoint', 'channel_id', 'request_date',
                    'hit', 'status',
                ],
                name='unique_public_access_stat',
            ),
        ]


class SourceHealth(models.Model):
    consecutive_failures = models.PositiveIntegerField(default=0)
    source_id = models.CharField(max_length=64)
    kind = models.CharField(max_length=12, choices=[('epg','节目（含预览）'),('catalog','频道目录'),('xmltv','XMLTV 更新')])
    checked_at = models.DateTimeField(default=timezone.now)
    success = models.BooleanField(default=False)
    last_success_at = models.DateTimeField(null=True, blank=True)
    success_message = models.CharField(max_length=700, blank=True)
    success_context = models.CharField(max_length=180, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    success_count = models.PositiveIntegerField(default=0)
    failure_count = models.PositiveIntegerField(default=0)
    category = models.CharField(max_length=20, blank=True)
    reason = models.CharField(max_length=700, blank=True)
    context = models.CharField(max_length=180, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = '来源健康状态'
        verbose_name_plural = '来源健康状态'
        constraints = [models.UniqueConstraint(fields=['source_id','kind'], name='unique_source_health_kind')]


class SourceEnvironment(models.Model):
    source_id=models.CharField('来源 ID',max_length=20,unique=True)
    proxies=models.TextField('代理列表',blank=True,default='')
    extra_env=models.JSONField('其他环境变量',default=dict,blank=True)
    workers=models.PositiveSmallIntegerField('并发数',default=1)
    updated_at=models.DateTimeField('更新时间',auto_now=True)
    updated_by=models.ForeignKey('auth.User',null=True,blank=True,on_delete=models.SET_NULL,related_name='+')

    class Meta:
        verbose_name='环境变量'
        verbose_name_plural='环境变量'

    def __str__(self):
        return self.source_id


class RuntimeConfig(models.Model):
    last_daily_full_refresh = models.DateField(null=True, blank=True, editable=False)
    SCHEDULE_MODES = [('interval', '每隔一段时间'), ('daily', '每天指定时间点')]
    auto_catalog = models.BooleanField('自动抓取频道列表', default=False)
    catalog_on_start = models.BooleanField('频道列表首次启用立即抓取', default=False)
    epg_schedule_mode = models.CharField('节目单定时方式', max_length=10, choices=SCHEDULE_MODES, default='interval')
    epg_schedule_times = models.CharField('节目单每天抓取时间', max_length=1000, blank=True, default='06:00,18:00')
    catalog_schedule_mode = models.CharField('频道列表定时方式', max_length=10, choices=SCHEDULE_MODES, default='interval')
    catalog_schedule_times = models.CharField('频道列表每天抓取时间', max_length=1000, blank=True, default='04:00')
    catalog_interval_seconds = models.PositiveIntegerField('频道列表抓取间隔（秒）', default=86400)
    auto_xmltv = models.BooleanField('独立定时更新 XMLTV 来源', default=False)
    xmltv_on_start = models.BooleanField('XMLTV 首次启用立即更新', default=True)
    xmltv_schedule_mode = models.CharField('XMLTV 定时方式', max_length=10, choices=SCHEDULE_MODES, default='interval')
    xmltv_schedule_times = models.CharField('XMLTV 每天更新时间', max_length=1000, blank=True, default='05:00,17:00')
    xmltv_interval_seconds = models.PositiveIntegerField('XMLTV 更新间隔（秒）', default=21600)
    fill_programme_gaps = models.BooleanField('补齐缺失节目时段', default=True, help_text='用“精彩继续”补齐当天空档，与跨午夜开关独立。')
    split_midnight = models.BooleanField('按日分割跨午夜节目', default=True, help_text='统一处理所有来源；前一天显示到 23:59，次日从 00:00 继续。保留原始数据，可随时关闭。')
    options = models.JSONField(default=dict, blank=True)
    auto_crawl = models.BooleanField('自动抓取节目单', default=True)
    crawl_on_start = models.BooleanField('首次启动立即抓取', default=True)
    interval_seconds = models.PositiveIntegerField('抓取间隔（秒）', default=21600)
    task_timeout_seconds = models.PositiveIntegerField('单次任务超时（秒）', default=3600)
    source_timeout_seconds = models.PositiveIntegerField('单个来源目录超时（秒）', default=120)

    class Meta:
        verbose_name = '设置中心'
        verbose_name_plural = '设置中心'


class AutoScheduleState(models.Model):
    kind = models.CharField(max_length=20, primary_key=True)
    signature = models.TextField()
    next_run = models.DateTimeField()


class Channel(models.Model):
    sort_order = models.PositiveIntegerField('排序', default=0, db_index=True, help_text='数值越小越靠前；相同数值按 ID 排列。')
    from crawl.source_registry import get_source_choices
    source_choices = staticmethod(get_source_choices)
    need_get = [(1, "是"), (0, "否")]
    channel_id = models.CharField("频道来源网站ID", max_length=300, blank=True)
    tvg_name = models.CharField(
        "匹配用的tvg-name", null=False, max_length=100, db_index=True
    )
    name = models.CharField("频道显示名称", null=False, max_length=100, db_index=True)
    tvg_id = models.CharField('tvg-id', max_length=100, unique=True, null=True, blank=True,
                              help_text='XMLTV 对外频道 ID，可修改；留空时默认使用 tvg-name。同名频道请指定不同的 tvg-id。')
    sort = models.CharField(
        "频道分类", null=False, max_length=500, db_index=True
    )  # 1，2，3，4，5
    logo = models.CharField("台标地址", max_length=400, null=True, blank=True)
    last_program_date = models.DateField("最新节目日期", db_index=True, null=True, blank=True, default=datetime.date(2000, 1, 1))
    last_crawl_dt = models.DateTimeField("最近的采集日期", auto_now=True, null=True)
    create_dt = models.DateTimeField("创建日期", auto_now_add=True, null=True)
    descr = models.CharField("频道描述", max_length=500, null=True, blank=True)
    has_epg = models.IntegerField(
        "是否有节目表", choices=need_get, default=0, db_index=True
    )
    ineed = models.IntegerField(
        "是否需获取", choices=need_get, default=0, db_index=True
    )
    source = models.CharField(
        "节目来源", choices=get_source_choices, max_length=50, db_index=True, null=True, blank=True
    )
    recrawl = models.IntegerField(
        "需重新获取当天数据", choices=need_get, db_index=True, default=0,
        help_text='与总开关同时开启时，每轮重新获取当天已有节目；默认未来日期只补缺失，除非另开前 N 天重抓策略。需同时启用“是否有节目表”和“是否需获取”。保存不会立即抓取。'
    )
    patten = models.CharField("本频道正则", max_length=100, null=True, blank=True)
    remark = models.CharField("备注", max_length=500, null=True, blank=True)

    def __str__(self):
        return "-".join(
            [str(self.id), self.name, self.tvg_name, self.source if self.source else ""]
        )

    class Meta:
        verbose_name = "频道列表"
        verbose_name_plural = "频道列表"

    @property
    def xmltv_id(self):
        return self.tvg_id or str(self.pk)

    # 获取需要抓取的频道，如果需要重新抓取，则使用，recrawl = 1
    def get_crawl_channels(self, need_date, recrawl=0):
        from django.db.models import Exists, OuterRef, CharField
        from django.db.models.functions import Cast
        coverage=Epg.objects.filter(channel_id=Cast(OuterRef('pk'),output_field=CharField()),program_date=need_date)
        channels=self.objects.filter(ineed=1,has_epg=1).annotate(day_covered=Exists(coverage))
        from .options import options
        eligible=Q(day_covered=False)
        if options()['enable_recrawl']:
            if recrawl == 1 or need_date==timezone.localdate():eligible |= Q(recrawl=1)
        return channels.filter(eligible)

    def get_spec_channel(self, name=0, id=0):
        if name:
            ret = self.objects.filter(tvg_name__icontains=name)[:1]
            if ret.count() == 0:
                ret = self.objects.filter(name__icontains=name)[:1]
        elif id:
            ret = self.objects.filter(id=id)
        else:
            ret = self.objects.filter(tvg_name="CCTV1")
        return ret

    def get_need_channels(self, sorts):
        from .ordering import ordered_channels
        if sorts == "all":
            channels = self.objects.filter(ineed=1, has_epg=1)
        else:
            from .channel_categories import matching
            channels = self.objects.filter(matching(sorts), ineed=1, has_epg=1)
        channels = ordered_channels(channels)
        return [channels, channels.values_list("id", flat=True)]

    def clean(self):
        from .channel_categories import serialize
        self.sort=serialize(self.sort)
        from .catalog import parse_mapping_entries, SOURCE_NAMES
        from django.core.exceptions import ValidationError
        import re
        if not self.tvg_id:
            self.tvg_id = (self.tvg_name or '').strip()
        if self.tvg_id:
            self.tvg_id = self.tvg_id.strip()
            if self.tvg_id == '9999':
                raise ValidationError({'tvg_id': '9999 为占位节目保留 ID，请使用其他值。'})
            if re.search(r'''[\s<>&"']''', self.tvg_id):
                raise ValidationError({'tvg_id': 'tvg-id 不能包含空白、尖括号、引号或 &。'})
            if Channel.objects.exclude(pk=self.pk).filter(tvg_id=self.tvg_id).exists():
                raise ValidationError({'tvg_id': '该 tvg-id 已被其他频道使用，请为同名频道指定不同的 tvg-id。'})
        mapping = parse_mapping_entries(self.channel_id)
        if not mapping:
            raise ValidationError({'channel_id': '请从来源目录选择频道，或填写来源 ID。'})
        if self.source not in SOURCE_NAMES:
            raise ValidationError({'source': '请选择当前支持的主来源。'})
        if not any(source == self.source for source, _ in mapping):
            raise ValidationError({'source': '主来源必须包含在频道来源 ID 中。'})
        from .catalog import mapping_text
        first = next(index for index, (source, _) in enumerate(mapping) if source == self.source)
        self.channel_id = mapping_text([mapping[first], *mapping[:first], *mapping[first+1:]])

    @property
    def category_names(self):
        from .channel_categories import names
        return names(self.sort)

    @property
    def primary_category(self):
        return next(iter(self.category_names),'')

    def save(self, *args, **kwargs):
        previous = (type(self).objects.filter(pk=self.pk)
                    .values('source','channel_id','tvg_name','tvg_id','has_epg','ineed').first()) if self.pk else None
        if not self.pk and not self.sort_order:
            from django.db.models import Max
            self.sort_order = (Channel.objects.aggregate(value=Max('sort_order'))['value'] or 0) + 10
        self.clean()
        updated = kwargs.get('update_fields')
        if updated is not None and previous:
            updated = set(updated)
            if self.source != previous['source'] and 'channel_id' not in updated:
                updated.add('channel_id')
            if self.tvg_id != previous['tvg_id'] and 'tvg_id' not in updated:
                updated.add('tvg_id')
            kwargs['update_fields'] = updated
        def changed(key):
            return previous and (updated is None or key in updated) and previous[key] != getattr(self,key)
        reset_empty = (changed('source') or changed('channel_id') or
                       (changed('has_epg') and self.has_epg == 1) or
                       (changed('ineed') and self.ineed == 1))
        with transaction.atomic():
            super().save(*args, **kwargs)
            if not previous or changed('channel_id') or changed('tvg_name'):
                from .catalog import sync_channel_links
                sync_channel_links(self if updated is None else type(self).objects.get(pk=self.pk))
            if reset_empty:
                ChannelEmptyDay.objects.filter(channel=self).delete()
                ChannelFailureDay.objects.filter(channel=self).delete()
                CrawlFailure.objects.filter(channel=self,resolved=False).update(
                    auto_attempts=0,next_retry=timezone.now())


class XmltvFeed(models.Model):
    SCHEDULE_MODES = [('inherit', '跟随全局 XMLTV 计划'), ('daily', '每天指定时间点'), ('interval', '每隔一段时间')]
    name = models.CharField('来源名称', max_length=80)
    url = models.URLField('XML / XML.GZ 地址', max_length=2000)
    priority = models.PositiveIntegerField(
        '兜底优先级', default=100,
        help_text='数值越小越优先；相同值按创建顺序。只影响 DIYP 的 XMLTV 兜底顺序。',
    )
    user_agent = models.CharField(
        '自定义 User-Agent', max_length=500, blank=True, default='',
        help_text='留空时使用内置浏览器 User-Agent。',
    )
    github_acceleration_enabled = models.BooleanField('启用 GitHub 加速重试', default=False)
    github_accelerators = models.TextField('GitHub 加速地址', blank=True, default='')
    diyp_fallback_enabled = models.BooleanField(
        '用于 DIYP 节目单兜底', default=True,
        help_text='本地频道没有节目时，允许按来源顺序查询此来源的保留库与快照；只影响节目单。',
    )
    enabled = models.BooleanField('启用自动更新', default=True)
    schedule_mode = models.CharField('单独更新时间', max_length=10, choices=SCHEDULE_MODES, default='inherit')
    schedule_times = models.CharField('单独每天更新时间', max_length=1000, blank=True, default='')
    schedule_interval_seconds = models.PositiveIntegerField('单独更新间隔（秒）', null=True, blank=True)
    schedule_signature = models.TextField(blank=True, default='', editable=False)
    schedule_next_run = models.DateTimeField(null=True, blank=True, editable=False)
    snapshot = models.CharField(max_length=100, blank=True, editable=False)
    last_updated = models.DateTimeField('最近成功更新', null=True, blank=True, editable=False)
    last_error = models.CharField('最近错误', max_length=300, blank=True, editable=False)
    channel_count = models.PositiveIntegerField('频道数', default=0, editable=False)
    programme_count = models.PositiveIntegerField('节目数', default=0, editable=False)

    class Meta:
        verbose_name = 'XMLTV 来源'
        verbose_name_plural = 'XMLTV 来源'
        ordering = ['priority', 'pk']

    def __str__(self):
        return self.name

    def clean(self):
        from urllib.parse import urlsplit
        from django.core.exceptions import ValidationError
        try:
            parsed = urlsplit(self.url)
            valid_url = (
                parsed.scheme in ('http', 'https')
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not parsed.fragment
            )
            parsed.port
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValidationError({'url': '请填写 HTTP 或 HTTPS 文件地址。'})
        if any(ord(char) < 32 or ord(char) == 127 for char in (self.user_agent or '')):
            raise ValidationError({
                'user_agent': 'User-Agent 不能包含换行或控制字符。'
            })
        values = []
        for line_number, raw in enumerate((self.github_accelerators or '').splitlines(), 1):
            value = raw.strip()
            if not value:
                continue
            try:
                mirror = urlsplit(value)
                valid_mirror = mirror.scheme == 'https' and bool(mirror.hostname) and not mirror.username and not mirror.password and not mirror.fragment
                mirror.port
                if any(char.isspace() or ord(char) < 32 for char in value) or len(value) > 4000:
                    valid_mirror = False
            except ValueError:
                valid_mirror = False
            if not valid_mirror:
                raise ValidationError({'github_accelerators': f'第 {line_number} 行必须是 HTTPS 加速地址，且不能包含账号密码或片段。'})
            if mirror.path in ('', '/') and parsed.hostname != 'raw.githubusercontent.com':
                raise ValidationError({'github_accelerators': f'第 {line_number} 行请填写完整文件加速 URL；只有 raw.githubusercontent.com 原地址支持仅填写加速前缀。'})
            if mirror.path in ('', '/') and not mirror.query:
                value = value.rstrip('/') + '/'
            if value not in values:
                values.append(value)
        if len(values) > 20:
            raise ValidationError({'github_accelerators': '最多配置 20 个加速地址。'})
        if self.github_acceleration_enabled and not values:
            raise ValidationError({'github_accelerators': '启用加速重试后，请至少填写一个加速地址。'})
        self.github_accelerators = '\n'.join(values)


class Epg(models.Model):
    end_inferred = models.BooleanField(default=False,editable=False)
    channel_id = models.CharField("频道ID", db_index=True, max_length=50)
    starttime = models.DateTimeField("开始时间", db_index=True)
    endtime = models.DateTimeField("结束时间", null=True)
    title = models.CharField("节目名称", max_length=200)
    descr = models.TextField("节目描述", null=True)
    program_date = models.DateField("节目所属于日期", db_index=True)
    crawl_dt = models.DateTimeField("采集时间", auto_now_add=True, null=True)
    source = models.CharField("节目来源", max_length=20, null=True)

    def __str__(self):
        return "%s %s %s" % (
            self.channel_id,
            self.starttime.astimezone(tz=tz_sh),
            self.title,
        )

    def to_dict(self):
        return {
            "channel_id": self.channel_id,
            "starttime": self.starttime,
            "endtime": self.endtime,
            "title": self.title,
            "descr": self.descr,
            "program_date": self.program_date,
            "source": self.source,
            'inferred_end':self.end_inferred,
        }

    class Meta:
        verbose_name = "节目表"
        verbose_name_plural = "节目表"
        indexes = [
            models.Index(
                fields=['channel_id', 'program_date', 'starttime'],
                name='epg_lookup_channel_day',
            ),
            models.Index(
                fields=['channel_id', 'starttime', 'endtime'],
                name='epg_lookup_channel_time',
            ),
        ]

    def save(self, *args, **kwargs):
        self.crawl_dt = timezone.now()
        super().save(*args, **kwargs)

    # 获取指定天数的EPG
    def get_epgs(self, channel_ids, need_program_date):
        from .runtime_config import get_config
        channel_ids = [
            str(value[0] if isinstance(value,(tuple,list)) and len(value)==1 else value)
            for value in channel_ids
        ]
        first=timezone.localdate()
        last=max(first,need_program_date)
        query=Q(program_date__gte=first,program_date__lte=last)
        if get_config().split_midnight:
            midnight=timezone.make_aware(datetime.datetime.combine(first,datetime.time.min))
            query |= Q(starttime__lt=midnight,endtime__gt=midnight)
            query |= Q(program_date=first-datetime.timedelta(days=1))
        return self.objects.filter(channel_id__in=channel_ids).filter(query).order_by('channel_id','starttime','pk')

    def get_single_epg(
        self, channel, need_date, *, config=None, opts=None, require_real=False,
    ):
        from .programmes import format_day
        if config is None:
            from .runtime_config import get_config
            config = get_config()
        if opts is None:
            from .options import options
            opts = options(config)
        query=Q(program_date=need_date)
        if config.split_midnight and need_date>datetime.date.min:
            midnight=timezone.make_aware(datetime.datetime.combine(need_date,datetime.time.min))
            query |= Q(starttime__lt=midnight,endtime__gt=midnight)
            query |= Q(program_date=need_date-datetime.timedelta(days=1))
        records=list(
            self.objects.filter(channel_id=str(channel.pk))
            .filter(query)
            .order_by('starttime', 'pk')
        )
        if require_real and not any(
            (row.title or '').strip()
            and (row.title or '').strip() != '精彩继续'
            for row in records
        ):
            return []
        return format_day(
            [epg.to_dict() for epg in records],
            need_date,
            channel_id=channel.pk,
            config=config,
            opts=opts,
        )
    def save_to_dbs(self, ret):
        from django.db import OperationalError
        success = 1
        msg = ""
        querylist = []
        for epg in ret["epgs"]:
            try:
                descr = epg.get("desc") or epg.get("descr") or ""
                querye = Epg(
                    channel_id=epg["channel_id"],
                    starttime=epg["starttime"].astimezone(tz=tz_sh),
                    endtime=(
                        epg["endtime"].astimezone(tz=tz_sh) if epg["endtime"] else None
                    ),
                    title=epg["title"],
                    descr=descr,
                    program_date=epg["program_date"],
                    source=ret["source"],
                    end_inferred=bool(epg.get('inferred_end')),
                )
                querylist.append(querye)
            except Exception as e:
                success = 0
                msg = "web-models-Epg-save_to_dbs %s" % (e)
                continue
        try:
            ret = self.objects.bulk_create(querylist)
        except OperationalError:
            raise
        except Exception as e:
            success = 0
            msg = "web-models-Epg-save_to_dbs bulk_create2： %s" % (e)
        return {"success": success, "data": ret, "msg": msg}

    # 删除某一频道的某一时间段的节目表_
    def del_channel_epgs(self, channel_id, program_date, last_program_date):
        if program_date == last_program_date:
            ret = self.objects.filter(
                channel_id=channel_id, program_date=program_date
            ).delete()
        else:
            ret = self.objects.filter(
                channel_id=channel_id,
                program_date__gte=program_date,
                program_date__lte=last_program_date,
            ).delete()
        return ret


class LogoMapping(models.Model):
    channel_name = models.CharField('映射频道名', max_length=100)
    normalized_name = models.CharField(
        '规范化频道名', max_length=100, unique=True, editable=False
    )
    logo_url = models.CharField('台标地址', max_length=400)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '台标频道映射'
        verbose_name_plural = '台标频道映射'
        ordering = ['channel_name', 'pk']

    def __str__(self):
        return f'{self.channel_name} → {self.logo_url}'

    def save(self, *args, **kwargs):
        from .catalog import name_key
        self.channel_name = (self.channel_name or '').strip()
        self.logo_url = (self.logo_url or '').strip()
        self.normalized_name = name_key(self.channel_name)
        if not self.channel_name or not self.normalized_name:
            raise ValueError('映射频道名不能为空。')
        return super().save(*args, **kwargs)


class Crawl_log(models.Model):
    LOG_LEVELS = ((1, "信息"), (2, "错误警告"))
    dt = models.DateTimeField("日志时间", auto_now_add=True, db_index=True)
    msg = models.TextField("内容", max_length=1000)
    level = models.IntegerField(
        "日志级别", choices=LOG_LEVELS, default=1
    )  # 1 正常信息 2 错误

    def __str__(self):
        return "%s-%s-%s" % (
            self.dt.strftime("%Y-%m-%d %H:%M"),
            self.msg,
            "警告" if self.level == 2 else "信息",
        )

    def save(self, *args, **kwargs):
        self.msg = self.msg[:900] + "..."
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = "抓取日志"
        verbose_name_plural = "抓取日志"


class Channel_list(models.Model):
    regions = models.JSONField('目录地区（相同结果可能为默认回落）', default=list, blank=True)
    is_alive_choice = ((0, "否"), (1, "是"))
    inner_channel_id = models.IntegerField("内部id", default=99999, db_index=True)
    out_channel_id = models.CharField("来源网站上的id", max_length=300)
    inner_name = models.CharField("内部tvg-name", max_length=100, blank=True)
    out_name = models.CharField("来源网站上的名称", max_length=160)
    normalized_name = models.CharField('合并匹配名称', max_length=160, db_index=True, blank=True)
    search_identifier = models.CharField('来源原始频道 ID',max_length=300,blank=True,default='',editable=False)
    logo = models.CharField('台标', max_length=500, blank=True)
    category = models.CharField('分类', max_length=100, blank=True)
    source = models.CharField("来源网站", max_length=20)
    is_alive = models.IntegerField(
        "来源网站上是否仍然存在", choices=is_alive_choice, default=1
    )
    create_date = models.DateField("加入日期", auto_now_add=True)
    update_date = models.DateField("更新日期", default=datetime.date.today)

    # del_date = models.DateField('来源网站取消日期',auto_now_add=True)
    def save(self,*args,**kwargs):
        from .catalog_identifiers import searchable_identifier
        self.search_identifier=searchable_identifier(self.source,self.out_channel_id)
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields']=set(kwargs['update_fields'])|{'search_identifier'}
        return super().save(*args,**kwargs)

    def __str__(self):
        return "%s-%s-%s" % (self.inner_channel_id, self.inner_name, self.out_name)

    class Meta:
        verbose_name = "频道来源整理表"
        verbose_name_plural = "频道来源整理表"
        constraints = [models.UniqueConstraint(fields=['source', 'out_channel_id'], name='catalog_source_id_unique')]

    def save_to_db(self, channels):
        from .catalog import refresh_catalog
        if not channels:
            return {'success': 0, 'msg': '来源返回空列表，保留已有目录。'}
        result = refresh_catalog(channels[0]['source'], channels)
        return {'success': 1, 'msg': str(result)}


class Task(models.Model):
    KINDS = [('logo','转存频道台标'),('backup','完整备份'),('restore','恢复备份'),('cleanup','清理日志与缓存'),('retry','补抓失败项'),('purge', '删除节目单'), ('catalog', '抓取频道目录'), ('epg', '抓取节目单'), ('epg_override', '指定日期覆盖重抓'), ('xml', '重新生成 XML'), ('xmltv', '更新 XMLTV 来源'), ('push', '推送到 Git 仓库')]
    STATES = [('queued', '排队中'), ('running', '运行中'), ('success', '已完成'),
              ('partial', '部分完成'), ('failed', '失败'), ('cancelled', '已取消')]
    kind = models.CharField('任务', max_length=20, choices=KINDS + [('notify','发送异常通知')])
    source = models.CharField('来源', max_length=30, blank=True)
    status = models.CharField('状态', max_length=20, choices=STATES, default='queued', db_index=True)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, verbose_name='提交人')
    params = models.JSONField(default=dict, blank=True)
    details = models.JSONField(default=list, blank=True)
    summary = models.TextField('结果', blank=True)
    cancel_requested = models.BooleanField(default=False)
    created_at = models.DateTimeField('提交时间', auto_now_add=True)
    started_at = models.DateTimeField('开始时间', null=True, blank=True)
    finished_at = models.DateTimeField('结束时间', null=True, blank=True)

    class Meta:
        verbose_name = '后台任务'
        verbose_name_plural = '后台任务'

    def __str__(self):
        return f'#{self.pk} {self.get_kind_display()} · {self.get_status_display()}'

    @property
    def source_label(self):
        from crawl.source_registry import get_source_names
        names = get_source_names()
        if self.kind == 'epg_override':
            day = self.params.get('date', '—')
            end = self.params.get('end_date')
            when = f'{day} ~ {end}' if end and end != day else day
            scope = self.params.get('scope', 'all')
            if scope == 'categories':
                return f'{when} · {len(self.params.get("categories") or [])} 个分组'
            if scope == 'sources':
                sources = self.params.get('sources') or []
                label = '、'.join(sources[:3])
                if len(sources) > 3:
                    label += f' 等 {len(sources)} 个'
                return f'{when} · 来源 {label}'
            if scope == 'problems':
                return f'{when} · 异常频道 {len(self.params.get("problems") or [])} 类'
            if scope == 'channels':
                return f'{when} · {len(self.params.get("channel_ids") or [])} 个频道'
            return f'{when} · 全部已启用频道'
        if self.params.get('sources') and self.kind != 'epg_override':
            return ' → '.join(names.get(source, source) for source in self.params['sources'])
        if self.source:
            label = names.get(self.source, self.source)
            return f'{label}（滚动补全）' if self.params.get('rolling_refresh') else label
        if self.kind == 'catalog':
            return '全部来源' if self.params.get('all_sources') else '按设置范围'
        if self.kind == 'xmltv':
            return f"已选 {len(self.params['feed_ids'])} 个 XMLTV 来源" if self.params.get('feed_ids') else '全部已启用 XMLTV 来源'
        if self.kind == 'push':
            provider = {'github': 'GitHub', 'gitee': 'Gitee'}.get(self.params.get('provider'), 'Git 仓库')
            repository = self.params.get('repository')
            return f'{provider} · {repository}' if repository else provider
        if self.kind == 'xml':
            return '已配置的 XML 导出文件'
        if self.kind == 'logo':
            return f"全部 {len(self.params.get('channel_ids', []))} 个频道（含停用频道）"
        if self.kind == 'epg' and self.params.get('channel_ids'):
            return f"已选 {len(self.params['channel_ids'])} 个频道"
        return {
            'epg': '全部已启用频道', 'notify': '异常通知', 'backup': '完整备份',
            'cleanup': '日志、缓存与旧备份', 'restore': '备份恢复', 'retry': '失败节目补抓',
            'purge': '删除节目单', 'push': 'Git 仓库推送',
        }.get(self.kind, '—')


class CrawlFailure(models.Model):
    channel=models.ForeignKey(Channel,on_delete=models.CASCADE)
    program_date=models.DateField(db_index=True)
    reason=models.CharField(max_length=700,blank=True)
    attempts=models.PositiveIntegerField(default=0)
    auto_attempts=models.PositiveIntegerField(default=0)
    resolved=models.BooleanField(default=False,db_index=True)
    next_retry=models.DateTimeField(null=True,blank=True)
    last_failed=models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name='抓取失败项'
        verbose_name_plural='抓取失败项'
        constraints=[models.UniqueConstraint(fields=['channel','program_date'],name='unique_channel_failure_date')]


class ApiAccessKey(models.Model):
    name = models.CharField('名称', max_length=80)
    enabled = models.BooleanField('启用', default=True)
    allow_diyp = models.BooleanField('允许 DIYP', default=True)
    allow_debug = models.BooleanField(
        '允许 AI 调试 API',
        default=False,
        help_text='仅允许读取诊断数据；不授予抓取、修改设置或读取密钥值的权限。',
    )
    allow_write = models.BooleanField(
        '允许管理写入 API',
        default=False,
        help_text='允许通过独立管理接口批量更新频道台标和 XML 导出设置；默认关闭，不授予读取密钥或修改安全配置的权限。',
    )
    digest = models.CharField(max_length=64, unique=True, editable=False)
    fingerprint = models.CharField('密钥标识', max_length=16, editable=False)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)
    last_used_at = models.DateTimeField('最近使用', null=True, editable=False)

    class Meta:
        verbose_name = '接口访问密钥'
        verbose_name_plural = '接口访问密钥'

    def __str__(self):
        return self.name


class ApiRateBucket(models.Model):
    scope = models.CharField(max_length=8)
    identity = models.CharField(max_length=64)
    minute = models.BigIntegerField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['scope', 'identity', 'minute'], name='unique_api_rate_minute')]


class ChannelEmptyDay(models.Model):
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE)
    day = models.DateField()
    confirmed_empty = models.BooleanField(default=False)
    checked_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['channel', 'day'], name='unique_channel_empty_day')]


class ChannelFailureDay(models.Model):
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE)
    day = models.DateField(db_index=True)
    consecutive_failures = models.PositiveIntegerField(default=0)
    max_consecutive_failures = models.PositiveIntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '频道连续失败证据'
        verbose_name_plural = '频道连续失败证据'
        constraints = [models.UniqueConstraint(fields=['channel', 'day'], name='unique_channel_failure_day')]
        indexes = [models.Index(fields=['day', 'consecutive_failures'], name='channel_failure_day_streak')]


class ChangeSet(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    actor = models.CharField('操作来源', max_length=120, blank=True, default='')
    title = models.CharField(max_length=180)
    entries = models.JSONField(default=list)
    undone_at = models.DateTimeField(null=True, blank=True)
    undone_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    undone_actor = models.CharField('撤销来源', max_length=120, blank=True, default='')

    class Meta:
        verbose_name = '修改记录'
        verbose_name_plural = '修改记录'
        ordering = ['-pk']


class InspectionReport(models.Model):
    created_at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    day = models.DateField()
    channel_count = models.PositiveIntegerField(default=0)
    issues = models.JSONField(default=list)
    summary = models.JSONField(default=dict)

    class Meta:
        verbose_name = '频道体检'
        verbose_name_plural = '频道体检'
        ordering = ['-pk']


class CatalogChange(models.Model):
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    source = models.CharField(max_length=64, db_index=True)
    kind = models.CharField(max_length=20, choices=[('added','新增'),('removed','下架'),('renamed','改名'),('returned','重新上架'),('id_changed','疑似 ID 变化')])
    old_id = models.CharField(max_length=300, blank=True)
    new_id = models.CharField(max_length=300, blank=True)
    old_name = models.CharField(max_length=160, blank=True)
    new_name = models.CharField(max_length=160, blank=True)
    status = models.CharField(max_length=12, default='pending', choices=[('pending','待处理'),('applied','已处理'),('dismissed','已忽略')], db_index=True)
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        verbose_name = '目录变更'
        verbose_name_plural = '目录变更'
        ordering = ['-pk']


class AlertState(models.Model):
    key = models.CharField(max_length=150, unique=True)
    active = models.BooleanField(default=False)
    cycle = models.PositiveIntegerField(default=0)
    sequence = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=700, blank=True)
    last_event_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = '异常状态'
        verbose_name_plural = '异常状态'


class AlertEvent(models.Model):
    state = models.ForeignKey(AlertState, on_delete=models.CASCADE, related_name='events')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    unique_key = models.CharField(max_length=200, unique=True)
    phase = models.CharField(max_length=12)
    message = models.CharField(max_length=700)
    status = models.CharField(max_length=12, default='pending', db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt = models.DateTimeField(default=timezone.now)
    delivered_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=180, blank=True)

    class Meta:
        verbose_name = '异常通知'
        verbose_name_plural = '异常通知'
        ordering = ['-pk']

