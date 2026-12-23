import datetime

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from web.models import Channel, Epg
from web.runtime_config import get_config
from web.settings_form import SettingsForm


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class PublicCategoryVisibilityTests(TestCase):
    def setUp(self):
        self.config = get_config()
        self.config.options = {'web_rate_limit_enabled': False, 'public_show_empty_categories': False}
        self.config.save()
        self.channels = {}
        for index, (name, group) in enumerate((('开放频道', '央视'), ('隐藏频道', '香港'),
                                              ('多分组频道', '央视|香港'), ('未分组频道', ''),
                                              ('其他频道', '广东'))):
            channel = Channel.objects.create(name=name, tvg_name=f'scope-{index}', tvg_id=f'scope-{index}',
                                             sort=group, source='cctv', channel_id='<cctv:cctv1>',
                                             ineed=1, has_epg=1)
            self.channels[name] = channel
            start = timezone.now()
            Epg.objects.create(channel_id=str(channel.pk), program_date=timezone.localdate(),
                               starttime=start, endtime=start + datetime.timedelta(hours=1),
                               title=name + '节目', source='cctv')

    def scope(self, selected):
        self.config.options['public_visible_categories'] = selected
        self.config.save()

    def ids(self, response):
        self.assertEqual(response.status_code, 200)
        return {channel.name for channel in response.context['channels']}

    def detail(self, name):
        return reverse('public-channel', args=[self.channels[name].pk])

    def test_default_all_and_private_cache(self):
        response = self.client.get('/')
        self.assertEqual(self.ids(response), set(self.channels))
        self.assertIn('private', response['Cache-Control'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('Cookie', response['Vary'])

    def test_whitelist_filters_rows_badges_navigation_and_statistics(self):
        self.scope(['央视'])
        response = self.client.get('/')
        self.assertEqual(self.ids(response), {'开放频道', '多分组频道'})
        self.assertEqual(response.context['channel_no'], 2)
        self.assertEqual(response.context['channel_total'], 2)
        self.assertEqual(response.context['epg_no'], 2)
        self.assertEqual([item['label'] for item in response.context['public_categories']], ['央视'])
        self.assertNotContains(response, '香港')
        for channel in response.context['channels']:
            self.assertEqual(channel.public_category_names, ['央视'])

    def test_empty_whitelist_hides_all_including_empty_navigation_groups(self):
        self.config.options['public_show_empty_categories'] = True
        self.scope([])
        response = self.client.get('/')
        self.assertEqual(self.ids(response), set())
        self.assertEqual(response.context['public_categories'], [])
        self.assertEqual(response.context['epg_no'], 0)
        self.assertEqual(self.client.get(self.detail('开放频道')).status_code, 404)

    def test_ungrouped_choice_and_complete_token_matching(self):
        self.scope([''])
        self.assertEqual(self.ids(self.client.get('/')), {'未分组频道'})
        self.scope(['央'])
        self.assertEqual(self.ids(self.client.get('/')), set())

    def test_search_status_and_manual_group_urls_cannot_bypass(self):
        self.scope(['央视'])
        self.assertEqual(self.ids(self.client.get('/', {'q': '隐藏频道'})), set())
        self.assertEqual(self.ids(self.client.get('/', {'q': 'scope-1', 'status': 'empty'})), set())
        self.assertEqual(self.client.get('/', {'sort': '香港'}).status_code, 404)
        self.assertEqual(self.client.get('/category/overseas/').status_code, 404)
        self.assertEqual(self.ids(self.client.get('/category/cctv/')), {'开放频道', '多分组频道'})

    def test_preset_matches_only_allowed_groups_even_on_multi_category_channel(self):
        self.scope(['央视', '台湾'])
        self.assertEqual(self.ids(self.client.get('/category/overseas/')), set())

    def test_hidden_detail_blocked_by_id_name_and_legacy_web_route(self):
        self.scope(['央视'])
        channel = self.channels['隐藏频道']
        for url in (self.detail(channel.name), reverse('public-channel-name', args=[channel.name]),
                    '/api/web/?channel_id=' + str(channel.pk)):
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_shared_detail_filters_badges_and_siblings_including_legacy_route(self):
        self.scope(['央视'])
        channel = self.channels['多分组频道']
        for url in (self.detail(channel.name), '/api/web/?channel_id=' + str(channel.pk)):
            response = self.client.get(url, {'group': '香港', 'channel_id': channel.pk})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context['public_category_names'], ['央视'])
            self.assertEqual(response.context['sibling_group'], '央视')
            self.assertEqual({row.name for row in response.context['siblings']}, {'开放频道', '多分组频道'})
            self.assertNotContains(response, '香港')

    def test_regular_user_restricted_staff_and_superuser_bypass_logout_restores_scope(self):
        self.scope([])
        User = get_user_model()
        for name, flags, expected in (('regular', {}, set()), ('staff', {'is_staff': True}, set(self.channels)),
                                      ('super', {'is_superuser': True}, set(self.channels))):
            user = User.objects.create_user(name, **flags)
            self.client.force_login(user)
            self.assertEqual(self.ids(self.client.get('/')), expected)
            self.assertEqual(self.client.get(self.detail('隐藏频道')).status_code, 200 if flags else 404)
            self.client.logout()
            self.assertEqual(self.ids(self.client.get('/')), set())

    def test_admin_navigation_is_not_restricted(self):
        self.scope([])
        user = get_user_model().objects.create_superuser('admin-groups', password='test')
        self.client.force_login(user)
        response = self.client.get('/admin/web/channel/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('香港', [item['label'] for item in response.context['display_categories']])

    def test_inactive_admin_does_not_bypass_and_scope_is_only_cached_on_request(self):
        from web.public_access import allowed_categories
        self.scope(['央视'])
        request = RequestFactory().get('/')
        request.user = get_user_model()(is_staff=True, is_active=False)
        self.assertEqual(allowed_categories(request), frozenset({'央视'}))
        self.scope([])
        self.assertEqual(allowed_categories(request), frozenset({'央视'}))
        self.assertEqual(allowed_categories(RequestFactory().get('/')), frozenset())

    def test_diyp_remains_available_for_hidden_group(self):
        query = {'ch': self.channels['隐藏频道'].tvg_id}
        before = self.client.get(reverse('diyp'), query).json()
        self.scope([])
        response = self.client.get(reverse('diyp'), query)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['channel_name'], '隐藏频道')
        self.assertEqual(response.json(), before)

    def form(self, **data):
        return SettingsForm(data={
            'task_timeout_seconds': self.config.task_timeout_seconds,
            'source_timeout_seconds': self.config.source_timeout_seconds,
            **data,
        }, instance=self.config)

    def test_settings_save_subset_empty_all_and_old_form_preservation(self):
        subset = self.form(public_visible_categories=['央视', ''])
        self.assertTrue(subset.is_valid(), subset.errors)
        subset.save()
        self.config.refresh_from_db()
        self.assertEqual(self.config.options['public_visible_categories'], ['央视', ''])
        old = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(old.is_valid(), old.errors)
        self.assertEqual(old.cleaned_data['public_visible_categories'], ['央视', ''])
        empty = self.form(_settings_full='1', _settings_version='8', _public_categories_version='1')
        self.assertTrue(empty.is_valid(), empty.errors)
        empty.save()
        self.config.refresh_from_db()
        self.assertEqual(self.config.options['public_visible_categories'], [])
        choices = [value for value, _ in self.form().fields['public_visible_categories'].choices]
        reset = self.form(public_visible_categories=choices)
        self.assertTrue(reset.is_valid(), reset.errors)
        reset.save()
        self.config.refresh_from_db()
        self.assertIsNone(self.config.options['public_visible_categories'])

    def test_settings_invalid_and_saved_missing_category(self):
        self.scope(['曾经存在'])
        form = self.form()
        self.assertIn(('曾经存在', '曾经存在'), form.fields['public_visible_categories'].choices)
        invalid = self.form(public_visible_categories=['未提供的分组'])
        self.assertFalse(invalid.is_valid())
        self.assertIn('public_visible_categories', invalid.errors)

    def test_new_groups_follow_restricted_or_unrestricted_mode(self):
        self.scope(['央视'])
        self.channels['其他频道'].sort = '新分组'
        self.channels['其他频道'].save()
        self.assertNotIn('其他频道', self.ids(self.client.get('/')))
        self.scope(None)
        self.assertIn('其他频道', self.ids(self.client.get('/')))
