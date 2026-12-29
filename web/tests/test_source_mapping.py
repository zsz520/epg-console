from django.test import TestCase
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.core.exceptions import ValidationError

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

    @override_settings(STORAGES={'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
    def test_quick_save_reconciles_directory_hints_after_manual_id_change(self):
        from web.quick_edit import revision
        self.client.force_login(get_user_model().objects.create_superuser('editor'))
        self.old.inner_channel_id = self.channel.pk
        self.old.inner_name = self.channel.tvg_name
        self.old.save()
        data = self.data('<tvmao:new-id>', [self.old.pk])
        data['_revision'] = revision(self.channel)
        response = self.client.post(f'/admin/channels/{self.channel.pk}/quick/', data)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['saved'])
        self.channel.refresh_from_db()
        self.old.refresh_from_db()
        self.new.refresh_from_db()
        self.assertEqual(self.channel.channel_id, '<tvmao:new-id>')
        self.assertEqual((self.old.inner_channel_id, self.old.inner_name), (99999, ''))
        self.assertEqual(self.new.inner_channel_id, self.channel.pk)
        self.channel.delete()
        self.new.refresh_from_db()
        self.assertEqual((self.new.inner_channel_id, self.new.inner_name), (99999, ''))

    def test_update_fields_source_persists_reordered_mapping_and_links(self):
        tvmao = Channel_list.objects.create(
            source='tvmao', out_channel_id='tvmao-one', out_name='电视猫频道',
            normalized_name='电视猫频道', is_alive=True,
        )
        self.channel.channel_id = '<cctv:cctv1><tvmao:tvmao-one>'
        self.channel.save()
        self.channel.source = 'tvmao'
        self.channel.save(update_fields=['source'])
        self.channel.refresh_from_db()
        tvmao.refresh_from_db()
        self.assertEqual(self.channel.channel_id, '<tvmao:tvmao-one><cctv:cctv1>')
        self.assertEqual(tvmao.inner_channel_id, self.channel.pk)

    def test_disabled_channel_allows_empty_source_and_mapping(self):
        data = self.data('', [])
        data['ineed'] = '0'
        data['source'] = ''
        form = ChannelForm(data, instance=self.channel)
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual((saved.ineed, saved.source, saved.channel_id), (0, '', ''))

        saved.ineed = 1
        with self.assertRaises(ValidationError) as error:
            saved.full_clean()
        self.assertIn('channel_id', error.exception.message_dict)

    def test_disabled_empty_mapping_ignores_stale_posted_source(self):
        data = self.data('', [])
        data['ineed'] = '0'
        data['source'] = 'tvmao'
        form = ChannelForm(data, instance=self.channel)
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertEqual((saved.ineed, saved.source or '', saved.channel_id or ''), (0, '', ''))

    def test_model_allows_disabled_channel_without_source(self):
        saved = Channel.objects.create(
            name='停用无来源', tvg_name='disabled-no-source',
            tvg_id='disabled-no-source', sort='测试', source='',
            channel_id='', ineed=0, has_epg=0,
        )
        self.assertEqual((saved.source or '', saved.channel_id or '', saved.ineed), ('', '', 0))
