import datetime

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from web.models import Channel, Epg
from web.public_channels import source_visible
from web.runtime_config import get_config


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class PublicSourceVisibilityTests(TestCase):
    def setUp(self):
        self.config = get_config()
        self.config.options = {'web_rate_limit_enabled': False}
        self.config.save()
        self.channel = Channel.objects.create(
            name='来源可见性测试', tvg_id='source-visibility', sort='央视',
            source='cctv', channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        )
        start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
        Epg.objects.create(channel_id=str(self.channel.pk), program_date=timezone.localdate(),
                           starttime=start, endtime=start + datetime.timedelta(hours=1),
                           title='来源显示测试节目', source='cctv')
        self.url = reverse('public-channel', args=[self.channel.pk])

    def assert_source(self, response, visible):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="channel-source"', count=1 if visible else 0)
        self.assertEqual(bool(response.context['source']), visible)
        self.assertIn('private', response['Cache-Control'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('Cookie', response['Vary'])

    def test_guest_defaults_to_hidden_in_both_detail_routes(self):
        self.assert_source(self.client.get(self.url), False)
        self.assert_source(self.client.get('/api/web/', {'channel_id': self.channel.pk}), False)
        self.assert_source(self.client.get(reverse('public-channel-name', args=[self.channel.name])), False)

    def test_logged_in_staff_sees_source_and_logout_hides_it(self):
        user = get_user_model().objects.create_user('source-staff', is_staff=True)
        self.client.force_login(user)
        self.assert_source(self.client.get(self.url), True)
        self.client.logout()
        self.assert_source(self.client.get(self.url), False)

    def test_regular_logged_in_account_is_treated_as_visitor(self):
        user = get_user_model().objects.create_user('source-visitor')
        self.client.force_login(user)
        self.assert_source(self.client.get(self.url), False)

    def test_switch_allows_visitors_and_hides_again_when_disabled(self):
        self.config.options['public_show_source'] = True
        self.config.save()
        self.assert_source(self.client.get(self.url), True)
        self.config.options['public_show_source'] = False
        self.config.save()
        self.assert_source(self.client.get(self.url), False)

    def test_no_programmes_still_hides_channel_fallback_source(self):
        Epg.objects.all().delete()
        self.assert_source(self.client.get(self.url), False)

    def test_inactive_staff_does_not_bypass_visitor_setting(self):
        request = RequestFactory().get(self.url)
        request.user = get_user_model()(username='inactive', is_staff=True, is_active=False)
        self.assertFalse(source_visible(request))
