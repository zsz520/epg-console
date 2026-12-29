from django import forms
from django.core.exceptions import ValidationError
from .models import Channel, Channel_list, RuntimeConfig, XmltvFeed
from .catalog import combine, parse_mapping_entries, mapping_text, mapping_choices, mapping_choice_key, SOURCE_NAMES


def configure_primary_source(form, mapping, explain=True):
    choices = mapping_choices(mapping, getattr(form, 'xmltv_names', None))
    available = {key for key, _ in choices}
    primary = next((mapping_choice_key(source, identifier) for source, identifier in mapping
                    if source == form.instance.source and mapping_choice_key(source, identifier) in available), '')
    if not choices and form.is_bound:
        posted = str(form.data.get(form.add_prefix('source')) or '').strip()
        if posted:
            choices = [(posted, SOURCE_NAMES.get(posted, posted))]
    form.fields['source'] = forms.ChoiceField(label='节目来源', choices=[('', '自动选择第一个来源')] + choices,
        required=False, help_text='只能选择本频道已添加的来源；选择后移到来源 ID 首位。' if explain else '')
    form.initial['source'] = primary
    # Older pages post the generic xmltv provider. Keep their first XML file.
    key = form.add_prefix('source')
    if form.is_bound and form.data.get(key) == 'xmltv':
        xml = next((value for value, _ in choices if value.startswith('xmltv#')), None)
        if xml:
            form.data = form.data.copy()
            form.data[key] = xml


def select_primary(mapping, selected):
    first = next((index for index, (source, identifier) in enumerate(mapping)
                  if source in SOURCE_NAMES and (mapping_choice_key(source, identifier) == selected or not selected)), None)
    if first is None:
        return mapping, ''
    return [mapping[first], *mapping[:first], *mapping[first+1:]], mapping[first][0]


class RuntimeConfigForm(forms.ModelForm):
    UNITS = [('1', '秒'), ('60', '分钟'), ('3600', '小时'), ('86400', '天')]
    interval_seconds = forms.IntegerField(label='节目单间隔数值', min_value=1, max_value=2592000,
        help_text='按所选单位计算，从上次全量任务完成后等待；最短 60 秒，最长 30 天。')
    epg_interval_unit = forms.ChoiceField(label='节目单间隔单位', choices=UNITS, required=False)
    catalog_interval_seconds = forms.IntegerField(label='频道列表间隔数值', min_value=1, max_value=2592000,
        help_text='从上次全量频道列表任务完成后等待；最短 60 秒，最长 30 天。')
    catalog_interval_unit = forms.ChoiceField(label='频道列表间隔单位', choices=UNITS, required=False)
    xmltv_interval_seconds = forms.IntegerField(label='XMLTV 间隔数值', min_value=1, max_value=2592000,
        help_text='从上次全量 XMLTV 任务完成后等待；最短 60 秒，最长 30 天。')
    xmltv_interval_unit = forms.ChoiceField(label='XMLTV 间隔单位', choices=UNITS, required=False)
    xmltv_schedule_times = forms.CharField(label='XMLTV 每天更新时间', required=False, max_length=1000,
        widget=forms.Textarea(attrs={'rows': 2, 'placeholder': '05:00,17:00'}))
    epg_schedule_times = forms.CharField(label='节目单每天抓取时间', required=False, max_length=1000,
        widget=forms.Textarea(attrs={'rows': 2, 'placeholder': '06:00,12:30,18:00'}))
    catalog_schedule_times = forms.CharField(label='频道列表每天抓取时间', required=False, max_length=1000,
        widget=forms.Textarea(attrs={'rows': 2, 'placeholder': '04:00,16:00'}))
    task_timeout_seconds = forms.IntegerField(label='节目单及其他任务超时（秒）', min_value=10, max_value=86400,
        help_text='默认 3600（60 分钟）；频道目录和独立 XMLTV 更新使用各自的整批任务超时。')
    source_timeout_seconds = forms.IntegerField(label='单个来源目录超时（秒）', min_value=5, max_value=3600,
        help_text='默认 120；对新开始的频道目录任务生效。')

    class Meta:
        model = RuntimeConfig
        fields = ('auto_crawl', 'epg_schedule_mode', 'interval_seconds', 'epg_schedule_times', 'crawl_on_start',
                  'auto_catalog', 'catalog_schedule_mode', 'catalog_interval_seconds', 'catalog_schedule_times', 'catalog_on_start',
                  'auto_xmltv', 'xmltv_schedule_mode', 'xmltv_interval_seconds', 'xmltv_schedule_times', 'xmltv_on_start',
                  'task_timeout_seconds', 'source_timeout_seconds')
        help_texts = {'auto_crawl': '关闭后仍可手动提交任务；正在执行的任务会继续。',
                      'crawl_on_start': '仅间隔模式、尚无自动调度记录时生效；每天定时模式按时间点执行。',
                      'auto_catalog': '按计划更新下方选定范围的来源目录；失败保留原目录，不会自动新增管理频道。新来源首次抓取由独立开关控制。',
                      'auto_xmltv': 'XMLTV 自动更新总开关；每个来源可跟随此处计划或单独覆盖更新时间。独立计划只更新 XML/XML.GZ 来源目录与本地快照，节目入库及合并导出仍由节目单任务完成。',
                      'xmltv_on_start': '仅间隔模式首次启用生效；每天定时模式按配置时间执行。',
                      'catalog_on_start': '仅间隔模式首次启用生效；未勾选时先等待一个间隔。'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for prefix, seconds_key in [('epg', 'interval_seconds'), ('catalog', 'catalog_interval_seconds'), ('xmltv', 'xmltv_interval_seconds')]:
            self.fields[prefix + '_schedule_times'].help_text = '北京时间（24 小时制）；多个时间可用逗号、空格或换行分隔，每天最多 48 个。'
            if not self.is_bound:
                seconds = getattr(self.instance, seconds_key)
                unit = next((v for v in (86400, 3600, 60) if seconds % v == 0), 1)
                self.initial[seconds_key] = seconds // unit
                self.initial[prefix + '_interval_unit'] = str(unit)
            else:
                # Accept old clients posting raw seconds; preserve newly added
                # controls when an older partial form does not contain them.
                self.fields[seconds_key].required = seconds_key in self.data
                self.fields[prefix + '_schedule_mode'].required = False

    def clean(self):
        data = super().clean()
        from .scheduling import parse_times
        full = self.data.get('_settings_full') == '1'
        modern = self.data.get('_settings_version') in ('2','3','4','5','6','7','8')
        for key in ('auto_crawl', 'crawl_on_start', 'auto_catalog', 'catalog_on_start', 'epg_schedule_mode', 'catalog_schedule_mode',
                    'epg_schedule_times', 'catalog_schedule_times', 'auto_xmltv', 'xmltv_on_start',
                    'xmltv_schedule_mode', 'xmltv_schedule_times'):
            boolean = key in ('auto_crawl', 'crawl_on_start', 'auto_catalog', 'catalog_on_start', 'auto_xmltv', 'xmltv_on_start')
            preserve = not full or not boolean or (key.startswith(('auto_xmltv', 'xmltv_')) and not modern)
            if key not in self.data and preserve:
                data[key] = getattr(self.instance, key)
        for prefix, seconds_key in [('epg', 'interval_seconds'), ('catalog', 'catalog_interval_seconds'), ('xmltv', 'xmltv_interval_seconds')]:
            value = data.get(seconds_key)
            if seconds_key not in self.data:
                data[seconds_key] = getattr(self.instance, seconds_key)
            elif value is not None:
                seconds = value * int(data.get(prefix + '_interval_unit') or '1')
                if not 60 <= seconds <= 2592000:
                    self.add_error(seconds_key, '间隔须为 60 秒至 30 天。')
                else:
                    data[seconds_key] = seconds
            key = prefix + '_schedule_times'
            try:
                times = parse_times(data.get(key) or '')
                if data.get(prefix + '_schedule_mode') == 'daily' and not times:
                    raise ValueError('每天定时至少需要一个时间点。')
                data[key] = ','.join(times)
            except ValueError as exc:
                self.add_error(key, str(exc))
        return data


class XmltvFeedForm(forms.ModelForm):
    INTERVAL_UNITS = RuntimeConfigForm.UNITS
    priority = forms.IntegerField(
        label='兜底优先级', min_value=0, max_value=9999, initial=100,
        help_text='数值越小越优先；相同值按创建顺序。只影响 DIYP 的 XMLTV 兜底顺序。',
    )
    schedule_interval_value = forms.IntegerField(label='单独间隔数值', min_value=1, max_value=2592000, required=False)
    schedule_interval_unit = forms.ChoiceField(label='单独间隔单位', choices=INTERVAL_UNITS, required=False)

    class Meta:
        model = XmltvFeed
        fields = ('name', 'url', 'priority', 'user_agent', 'github_acceleration_enabled', 'github_accelerators', 'diyp_fallback_enabled', 'enabled', 'schedule_mode', 'schedule_times')
        widgets = {
            'github_accelerators': forms.Textarea(attrs={'rows': 4, 'placeholder': 'https://gh.112114.us.kg/https://raw.githubusercontent.com/user/repo/main/epg.xml\nhttps://another-mirror.example/https://raw.githubusercontent.com/user/repo/main/epg.xml'}),
            'schedule_times': forms.Textarea(attrs={'rows': 2, 'placeholder': '05:00,17:00'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # An old XMLTV admin page opened before the upgrade does not contain
        # either new field. Preserve both values instead of resetting them.
        if (
            self.is_bound
            and self.instance.pk
            and 'user_agent' not in self.data
            and 'diyp_fallback_enabled' not in self.data
        ):
            self.data = self.data.copy()
            self.data['user_agent'] = self.instance.user_agent
            self.data['diyp_fallback_enabled'] = (
                'on' if self.instance.diyp_fallback_enabled else ''
            )
        if self.is_bound and 'priority' not in self.data:
            self.data = self.data.copy()
            self.data['priority'] = str(
                self.instance.priority if self.instance.pk else 100
            )
        self.fields['schedule_mode'].help_text = '选择“跟随全局”时，使用设置中心中的 XMLTV 更新时间与间隔。单独计划只覆盖时间；设置中心的 XMLTV 自动更新开关仍是总开关。'
        self.fields['schedule_times'].help_text = '仅用于“每天指定时间点”；北京时间，支持逗号、空格或换行分隔，最多 48 个时间点。'
        self.fields['user_agent'].help_text = '可留空。部分来源会拒绝默认请求，可填写来源要求的浏览器 User-Agent；代理、GitHub 加速和密钥仍由环境变量与来源设置管理。'
        self.fields['diyp_fallback_enabled'].help_text = '默认开启。仅控制 DIYP 节目单在本地启用频道没有节目时是否可用此来源兜底，与“启用自动更新”和独立台标匹配相互独立。多个来源按兜底优先级从小到大依次尝试，相同优先级按创建顺序。'
        self.fields['github_accelerators'].help_text = '开启后先尝试原地址，再依次尝试加速地址。每行一个完整 URL，或填写以 / 结尾的加速前缀（仅自动拼接 raw.githubusercontent.com 原地址）。最多 20 个，自动去重；每个地址内仍按顺序切换代理。全部失败保留旧数据；总任务超时仍由设置中心控制。'
        self.fields['schedule_interval_value'].help_text = '仅用于“每隔一段时间”；新建时预填当前全局间隔，可改为 60 秒至 30 天。'
        from .runtime_config import get_config
        global_seconds = get_config().xmltv_interval_seconds
        unit = next((value for value in (86400, 3600, 60) if global_seconds % value == 0), 1)
        self.initial.setdefault('schedule_interval_value', global_seconds // unit)
        self.initial.setdefault('schedule_interval_unit', str(unit))
        if not self.is_bound and self.instance.schedule_interval_seconds:
            seconds = self.instance.schedule_interval_seconds
            unit = next((value for value in (86400, 3600, 60) if seconds % value == 0), 1)
            self.initial['schedule_interval_value'] = seconds // unit
            self.initial['schedule_interval_unit'] = str(unit)

    def clean(self):
        data = super().clean()
        from .scheduling import parse_times
        mode = data.get('schedule_mode')
        if mode == 'daily':
            try:
                times = parse_times(data.get('schedule_times') or '')
                if not times:
                    raise ValueError('每天定时至少需要一个时间点。')
                data['schedule_times'] = ','.join(times)
            except ValueError as exc:
                self.add_error('schedule_times', str(exc))
            data['schedule_interval_seconds'] = None
        elif mode == 'interval':
            value = data.get('schedule_interval_value')
            if value is None:
                self.add_error('schedule_interval_value', '请填写单独更新间隔。')
            else:
                seconds = value * int(data.get('schedule_interval_unit') or '3600')
                if not 60 <= seconds <= 2592000:
                    self.add_error('schedule_interval_value', '单独更新间隔须为 60 秒至 30 天。')
                else:
                    data['schedule_interval_seconds'] = seconds
            data['schedule_times'] = ''
        else:
            data['schedule_times'] = ''
            data['schedule_interval_seconds'] = None
        return data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.schedule_interval_seconds = self.cleaned_data.get('schedule_interval_seconds')
        if self.instance.pk and any(key in self.changed_data for key in ('schedule_mode', 'schedule_times', 'schedule_interval_value', 'schedule_interval_unit')):
            instance.schedule_signature = ''
            instance.schedule_next_run = None
        if commit:
            instance.save()
        return instance


class ChannelListForm(forms.ModelForm):
    """Edit classification and the primary mapped provider in the channel table."""
    class Meta:
        model = Channel
        fields = ('name', 'tvg_id', 'tvg_name', 'sort', 'source', 'has_epg', 'ineed', 'recrawl')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # An old page submitted after upgrade must retain its existing switch.
        key = self.add_prefix('recrawl')
        if self.is_bound and key not in self.data:
            self.data = self.data.copy()
            self.data[key] = str(self.instance.recrawl)
        self.fields['sort'] = CategoryField(
            label='频道分类', max_length=500,
            widget=GroupInput(attrs={'placeholder': '选择或输入分组'}),
            help_text='可多选；在弹窗中拖动或使用上移／下移调整标签顺序，第一个分类决定主分组和频道排序。',
        )
        try:
            mapped = parse_mapping_entries(self.instance.channel_id or '')
        except ValidationError:
            # Older imports may contain incomplete IDs; keep the table accessible
            # so the channel can be opened and its mapping repaired.
            mapped = []
        self.mapped_sources = mapped
        configure_primary_source(self, mapped, explain=False)
        available = getattr(self.__class__, 'available_categories', None)
        if available is not None:
            self.fields['sort'].widget.available_names = available

    def clean_source(self):
        selected = self.cleaned_data.get('source')
        mapping, provider = select_primary(self.mapped_sources, selected)
        self.instance.channel_id = mapping_text(mapping)
        return provider

    def _post_clean(self):
        # The changelist only saves changed rows. Unchanged legacy records must
        # not block a valid edit to another channel on the same page.
        if self.is_bound and not self.has_changed():
            return
        super()._post_clean()


class CategoryField(forms.CharField):
    def to_python(self,value):
        from .channel_categories import serialize
        return serialize(value)


class GroupInput(forms.Widget):
    template_name = 'web/widgets/group_input.html'

    def value_from_datadict(self,data,files,name):
        from .channel_categories import names
        values=data.getlist(name) if hasattr(data,'getlist') else data.get(name,[])
        if isinstance(values,str):values=names(values)
        # Old clients may submit a single pipe-separated value.
        values=[item for value in values for item in names(value)]
        new=data.get(name+'_new','')
        return values+([new.strip()] if new.strip() else [])

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        from .channel_categories import names,all_names
        selected=names(value)
        available=getattr(self,'available_names',None)
        if available is None:
            available=all_names()
        context['groups']=[{'name':name,'selected':name in selected} for name in dict.fromkeys(selected+list(available))]
        context['selected_labels']='、'.join(selected) or '选择分类'
        return context

    class Media:
        js=['console/category-select.js']
        css={'all':['console/choice-select.css']}


class CatalogPicker(forms.Widget):
    template_name = 'web/widgets/catalog_picker.html'

    def value_from_datadict(self, data, files, name):
        return data.getlist(name) if hasattr(data, 'getlist') else data.get(name, [])

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context['selected'] = Channel_list.objects.filter(pk__in=value or [])
        from .options import options
        context.update(options())
        from django.utils import timezone
        import datetime
        today=timezone.localdate()
        context.update(preview_date=today.isoformat(),preview_min=(today-datetime.timedelta(days=context['preview_past_days'])).isoformat(),preview_max=(today+datetime.timedelta(days=context['preview_future_days'])).isoformat())
        context['sources'] = SOURCE_NAMES.items()
        from .models import XmltvFeed
        import json
        context['xmltv_feeds_json'] = json.dumps(dict((str(pk), name) for pk, name in XmltvFeed.objects.values_list('pk', 'name')), ensure_ascii=False)
        context['filter_sources']=list(SOURCE_NAMES.items())+[
            (f'xmltv:{pk}','XMLTV · '+name) for pk,name in XmltvFeed.objects.values_list('pk','name')]
        context['original_mapping'] = self.attrs.get('data-original-mapping', '')
        from django.db.models import Q
        try:
            entries=parse_mapping_entries(self.attrs.get('data-logo-mapping',context['original_mapping']))
        except ValidationError:
            entries=[]
        matched=Q(pk__in=value or [])
        for source,identifier in entries:
            matched |= Q(source=source,out_channel_id=identifier)
        context['logo_sources_json']=json.dumps([
            {'source':row.source,'identifier':row.out_channel_id,'logo':row.logo}
            for row in Channel_list.objects.filter(matched) if row.logo
        ],ensure_ascii=False)
        context['channel_pk'] = self.attrs.get('data-channel-pk', '')
        context['search_name'] = self.attrs.get('data-search-name', '')
        return context

    class Media:
        js = ['console/source-mapping.js', 'console/source-logos.js', 'console/catalog-picker.js', 'console/source-filter.js', 'console/source-preview.js']
        css={'all':['console/choice-select.css']}


class ChannelForm(forms.ModelForm):
    def clean_patten(self):
        from .channel_regex import validate_pattern
        value = self.cleaned_data.get('patten') or ''
        validate_pattern(value)
        return value

    sort=CategoryField(
        label='频道分类', max_length=500, widget=GroupInput,
        help_text='可多选；在弹窗中拖动或使用上移／下移调整标签顺序，第一个分类决定主分组和频道排序。',
    )
    sort_order = forms.IntegerField(label='排序', min_value=0, required=False,
        help_text='数值越小越靠前；新频道留空时排在最后。')

    def clean_sort_order(self):
        value = self.cleaned_data.get('sort_order')
        return self.instance.sort_order if value is None else value

    catalog_entries = forms.ModelMultipleChoiceField(
        label='从来源目录选择', queryset=Channel_list.objects.filter(is_alive=True),
        required=False, widget=CatalogPicker,
        help_text='可选择多个来源和不同 XMLTV 文件；按标签顺序抓取。相同脚本来源或同一 XMLTV 文件的不同频道 ID 需确认替换。')

    def _catalog_rows_for_mapping(self, mapping, rows):
        """Drop stale directory selections after a manual source-ID edit.

        The picker submits hidden directory row IDs as well as the editable
        mapping textarea. When the textarea is changed directly, old hidden
        rows must not be merged back into the new mapping. The picker itself
        keeps the textarea synchronized, so rows matching the new mapping are
        still accepted and new directory selections continue to work.
        """
        if not self.is_bound:
            return rows
        posted = (self.data.get(self.add_prefix('channel_id'), '') or '').strip()
        original = (self.instance.channel_id or '').strip()
        if posted == original:
            return rows
        # mapping_key intentionally collapses script-source IDs for conflict
        # detection. Here we need exact IDs so an old `<cctv:...>` row cannot
        # survive after the user manually replaces it with a new ID.
        allowed = set(mapping)
        return [row for row in rows
                if (row.source, row.out_channel_id) in allowed]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'logo' in self.fields:
            from .logos import readable_url
            if self.is_bound:
                key = self.add_prefix('logo')
                raw_logo = self.data.get(key, '')
                readable = readable_url(raw_logo)
                if readable != raw_logo:
                    data = self.data.copy()
                    data[key] = readable
                    self.data = data
            elif self.instance and self.instance.logo:
                self.initial['logo'] = readable_url(self.instance.logo)
        try:
            mapping = parse_mapping_entries(self.data.get(self.add_prefix('channel_id'), '') if self.is_bound else self.instance.channel_id)
            if self.is_bound:
                key = self.add_prefix('catalog_entries')
                ids = self.data.getlist(key) if hasattr(self.data, 'getlist') else self.data.get(key, [])
                rows = list(Channel_list.objects.filter(pk__in=ids, is_alive=True))
                mapping = combine(mapping, self._catalog_rows_for_mapping(mapping, rows))
        except (ValidationError, ValueError, TypeError):
            mapping = []
        configure_primary_source(self, mapping)
        if 'patten' in self.fields:
            self.fields['patten'].widget.attrs['placeholder'] = r'例如：^(?:CCTV|央视)1(?:\D|$)'
            self.fields['patten'].help_text = r'用于 DIYP 别名匹配，需在设置中心启用；忽略大小写。直接填写正则，不加 / 分隔符，\D、\+ 只写一个反斜杠。空值不参与匹配。'
        self.fields['catalog_entries'].widget.attrs['data-original-mapping'] = self.instance.channel_id or ''
        self.fields['catalog_entries'].widget.attrs['data-logo-mapping'] = mapping_text(mapping)
        self.fields['catalog_entries'].widget.attrs['data-channel-pk'] = self.instance.pk or ''
        self.fields['catalog_entries'].widget.attrs['data-search-name'] = (
            self.data.get('tvg_name', '') if self.is_bound else self.instance.tvg_name) or ''
        if not self.instance.pk:
            self.fields['has_epg'].initial = 1
            self.fields['ineed'].initial = 1

    class Meta:
        model = Channel
        fields = '__all__'
        widgets = {'channel_id': forms.Textarea(attrs={'rows': 3, 'cols': 70}),
                   'sort': GroupInput(attrs={'list': 'channel-group-options', 'placeholder': '选择已有分组，或输入新分组', 'autocomplete': 'off'})}

    class Media:
        js = ['console/channel-form.js']

    def clean(self):
        cleaned = super().clean()
        rows = list(cleaned.get('catalog_entries') or [])
        try:
            mapping = parse_mapping_entries(cleaned.get('channel_id', ''))
            mapping = combine(mapping, self._catalog_rows_for_mapping(mapping, rows))
            mapping, provider = select_primary(mapping, cleaned.get('source'))
            cleaned['channel_id'] = mapping_text(mapping)
            cleaned['source'] = provider
        except ValidationError as exc:
            self.add_error('catalog_entries', exc)
        return cleaned


class CatalogImportForm(forms.Form):
    selected = forms.ModelMultipleChoiceField(queryset=Channel_list.objects.filter(is_alive=True), widget=forms.MultipleHiddenInput)
    target = forms.ModelChoiceField(label='合并到已有频道（可选）', queryset=Channel.objects.order_by('name'), required=False,
                                   help_text='留空则按网站频道名称匹配已有频道；没有匹配时新建频道。')
