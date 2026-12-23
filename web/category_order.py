"""Settings field and progressively enhanced editor for category navigation."""
from django import forms

from .categories import ordered_names


class CategoryOrderWidget(forms.Textarea):
    template_name = 'web/widgets/category_order.html'

    def __init__(self, names=(), attrs=None):
        self.names = tuple(names)
        super().__init__({'rows': 6, **(attrs or {})})

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        preferred = [line.strip() for line in str(value or '').splitlines() if line.strip()]
        available = set(self.names) | set(preferred)
        widget = context['widget']
        widget['default_order'] = ordered_names(available)
        widget['current_order'] = ordered_names(available, preferred)
        widget['choices_id'] = widget['attrs'].get('id', name) + '-choices'
        return context


class CategoryOrderField(forms.CharField):
    def prepare_value(self, value):
        return '\n'.join(value) if isinstance(value, (list, tuple)) else value

    def clean(self, value):
        text = super().clean(value)
        result, seen = [], set()
        for line, raw in enumerate(text.splitlines(), 1):
            name = raw.strip()
            if not name:
                continue
            if len(name) > 50 or '|' in name or any(ord(char) < 32 for char in name):
                raise forms.ValidationError(f'第 {line} 行：分组名称最多 50 字，不能包含竖线或控制字符。')
            if name in seen:
                raise forms.ValidationError(f'第 {line} 行：分组“{name}”重复，请每个分组只填写一次。')
            result.append(name)
            seen.add(name)
        if len(result) > 200:
            raise forms.ValidationError('最多设置 200 个分组的顺序。')
        return result
