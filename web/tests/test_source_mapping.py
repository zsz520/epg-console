from django.test import TestCase

from web.forms import ChannelForm
from web.models import Channel, Channel_list


class SourceMappingEditTests(TestCase):
    def setUp(self):
        self.channel = Channel.objects.create(
            name='映射测试', tvg_name='mapping-test', tvg_id='mapping-test',
            sort='测试', source='tvmao', channel_id='<tvmao:old-id>',
            ineed=1, has_epg=1,
        )
        self.old = Channel_list.objects.create(
            source='tvmao', out_channel_id='old-id', out_name='旧频道',
            normalized_name='旧频道', is_alive=True,
        )
        self.new = Channel_list.objects.create(
            source='tvmao', out_channel_id='new-id', out_name='新频道',
            normalized_name='新频道', is_alive=True,
        )

    def data(self, mapping, selected):
        return {
            'name': self.channel.name, 'tvg_name': self.channel.tvg_name,
            'tvg_id': self.channel.tvg_id, 'sort': '测试', 'source': 'tvmao',
            'channel_id': mapping, 'catalog_entries': [str(pk) for pk in selected],
            'has_epg': '1', 'ineed': '1', 'recrawl': '0', 'sort_order': '10',
            'descr': '', 'remark': '', 'patten': '', 'logo': '',
        }

    def test_manual_source_id_change_drops_stale_hidden_directory_row(self):
        form = ChannelForm(self.data('<tvmao:new-id>', [self.old.pk]), instance=self.channel)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['channel_id'], '<tvmao:new-id>')

    def test_picker_synced_new_row_is_kept(self):
        form = ChannelForm(self.data('<tvmao:new-id>', [self.new.pk]), instance=self.channel)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['channel_id'], '<tvmao:new-id>')

    def test_unchanged_mapping_still_merges_selected_directory_rows(self):
        other = Channel_list.objects.create(
            source='chuanliu', out_channel_id='other-id', out_name='其他频道',
            normalized_name='其他频道', is_alive=True,
        )
        form = ChannelForm(self.data('<tvmao:old-id>', [self.old.pk, other.pk]), instance=self.channel)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['channel_id'], '<tvmao:old-id><chuanliu:other-id>')
