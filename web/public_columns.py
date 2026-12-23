"""Validated, ordered column choices shared by settings and public tables."""
from django import forms

COLUMNS = {'number': '序号', 'logo': '台标', 'name': '频道名称', 'tvg_name': 'tvg-name',
           'tvg_id': 'tvg-id', 'categories': '分类', 'programmes': '当天节目数', 'latest': '最新节目日期'}
DEFAULT_COLUMNS = list(COLUMNS)


def columns(value, *, show_logos=True):
    selected = [key for key in value if isinstance(key, str) and key in COLUMNS] if isinstance(value, list) else DEFAULT_COLUMNS
    selected = list(dict.fromkeys(selected))
    if 'name' not in selected:
        selected.insert(0, 'name')
    return [{'key': key, 'label': COLUMNS[key]} for key in selected if show_logos or key != 'logo']


class ColumnWidget(forms.Textarea):
    template_name = 'web/widgets/public_columns.html'

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        selected = str(value or '').splitlines()
        context['column_choices'] = [{'key': key, 'label': COLUMNS[key], 'selected': key in selected}
                                     for key in dict.fromkeys(selected + DEFAULT_COLUMNS) if key in COLUMNS]
        return context


class ColumnField(forms.CharField):
    def prepare_value(self, value):
        return '\n'.join(value) if isinstance(value, list) else value

    def clean(self, value):
        text = super().clean(value)
        if not text:
            return []
        result = [line.strip() for line in text.splitlines() if line.strip()]
        if any(key not in COLUMNS for key in result):
            raise forms.ValidationError('列标识无效，请使用下方说明中的标识。')
        if len(set(result)) != len(result):
            raise forms.ValidationError('同一显示列只能出现一次。')
        if 'name' not in result:
            raise forms.ValidationError('请至少保留“频道名称”（name）列，便于进入节目详情。')
        return result
