import hashlib
import json
from django import forms
from .forms import ChannelForm
from .models import Channel

SUPPLEMENTARY = ('descr', 'remark', 'patten')
FIELDS = ('name', 'tvg_id', 'tvg_name', 'sort', 'logo', 'source', 'channel_id', 'has_epg', 'ineed', 'recrawl', 'sort_order') + SUPPLEMENTARY


def revision(channel):
    values = {key: getattr(channel, key) for key in FIELDS}
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class QuickChannelForm(ChannelForm):
    class Meta(ChannelForm.Meta):
        model = Channel
        fields = ('name', 'tvg_id', 'tvg_name', 'sort', 'logo', 'catalog_entries',
                  'source', 'channel_id', 'has_epg', 'ineed', 'recrawl', 'sort_order') + SUPPLEMENTARY

    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.fields['recrawl'].required=False
        if self.is_bound:
            data = self.data.copy()
            for name in SUPPLEMENTARY:
                key = self.add_prefix(name)
                if key not in data:
                    data[key] = getattr(self.instance, name) or ''
            self.data = data
        for name in ('descr','remark'):
            self.fields[name].widget = forms.Textarea(attrs={'rows':3})

    @property
    def main_fields(self):
        return [self[name] for name in self.fields if name not in SUPPLEMENTARY]

    @property
    def supplementary_fields(self):
        return [self[name] for name in SUPPLEMENTARY]

    def clean_recrawl(self):
        value=self.cleaned_data.get('recrawl')
        return self.instance.recrawl if value in (None,'') else int(value)
