import datetime
import json

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from web.api_access import create_secret
from web.models import ApiAccessKey, Channel, Epg
from web.options import options
from web.path_config import DEFAULTS as PATH_DEFAULTS
from web.path_config import reload_urls
from web.runtime_config import get_config
from web.settings_form import SPECS, SettingsForm


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class ConfigurablePathTests(TestCase):
    def setUp(self):
        self.config = get_config()
        self.config.options = {'diyp_rate_limit_enabled': False}
        self.config.save()
        self.channel = Channel.objects.create(
            name='路径测试频道', tvg_name='path-test', tvg_id='path-test',
            sort='测试', source='cctv', channel_id='<cctv:cctv1>',
            ineed=1, has_epg=1, logo='/logo/path-test.png',
        )
        start = timezone.now()
        Epg.objects.create(
            channel_id=str(self.channel.pk), program_date=timezone.localdate(),
            starttime=start, endtime=start + datetime.timedelta(hours=1),
            title='路径测试节目', source='cctv',
        )
        key = ApiAccessKey.objects.create(
            name='path-test', allow_diyp=False, allow_debug=True, allow_write=True,
        )
        self.secret = create_secret(key)
        key.save()

    def tearDown(self):
        reload_urls(dict(PATH_DEFAULTS))
        super().tearDown()

    def form(self, **data):
        return SettingsForm(
            {'task_timeout_seconds': 3600, 'source_timeout_seconds': 120, **data},
            instance=self.config,
        )

    def test_prefix_validation_normalizes_and_rejects_conflicts(self):
        valid = self.form(epg_prefix='/feed/', web_prefix='site', admin_prefix='control')
        self.assertTrue(valid.is_valid(), valid.errors)
        self.assertEqual(valid.cleaned_data['epg_prefix'], 'feed')
        self.assertEqual(valid.cleaned_data['web_prefix'], 'site')
        self.assertEqual(valid.cleaned_data['admin_prefix'], 'control')
        for data in (
            {'epg_prefix': 'api'},
            {'epg_prefix': ''},
            {'epg_prefix': 'bad/path'},
            {'epg_prefix': 'same', 'web_prefix': 'same'},
            {'web_prefix': ' logo '},
        ):
            form = self.form(**data)
            self.assertFalse(form.is_valid(), data)

    def test_saved_api_paths_rebuild_routes_immediately(self):
        client = Client()
        response = client.post(
            '/api/ai/manage/settings/',
            data=json.dumps({
                'epg_prefix': 'feed',
                'web_prefix': 'site',
                'admin_prefix': 'control',
            }),
            content_type='application/json',
            HTTP_X_API_KEY=self.secret,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(reverse('diyp'), '/feed/')
        self.assertEqual(reverse('public-index'), '/site/')
        self.assertEqual(reverse('admin:index'), '/control/')
        self.assertEqual(client.get('/feed/', {'ch': '路径测试频道'}).status_code, 200)
        public = client.get('/site/')
        self.assertEqual(public.status_code, 200)
        self.assertContains(public, 'href="/site/"')
        self.assertContains(public, 'href="/control/"')
        self.assertEqual(client.get('/epg/', {'ch': '路径测试频道'}).status_code, 404)
        self.assertEqual(client.get('/web/').status_code, 404)
        admin = client.get('/control/')
        self.assertEqual(admin.status_code, 302)
        self.assertTrue(admin['Location'].startswith('/control/login/'))
        self.assertEqual(client.get('/admin/').status_code, 404)
        self.assertEqual(client.get('/', HTTP_X_API_KEY=self.secret).status_code, 404)
        self.assertEqual(client.get('/api/ai/', HTTP_X_API_KEY=self.secret).status_code, 200)
        self.assertEqual(client.get('/api/web/', HTTP_X_API_KEY=self.secret).status_code, 404)

    def test_settings_center_applies_new_admin_path(self):
        user = get_user_model().objects.create_superuser(
            'path-admin', password='test-only',
        )
        client = Client()
        client.force_login(user)
        response = client.post('/admin/settings/', {
            'task_timeout_seconds': '3600',
            'source_timeout_seconds': '120',
            'epg_prefix': 'feed-ui',
            'web_prefix': 'site-ui',
            'admin_prefix': 'control-ui',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], '/control-ui/settings/')
        self.assertEqual(client.get('/control-ui/settings/').status_code, 200)
        self.assertEqual(client.get('/admin/settings/').status_code, 404)

    def test_removed_web_api_settings_are_stripped(self):
        self.config.options = {
            **(self.config.options or {}),
            'web_api_enabled': False,
            'web_rate_limit_enabled': False,
            'web_rate_limit_per_minute': 1,
            'web_key_required': True,
        }
        self.config.save()
        current = options(self.config)
        for key in (
            'web_api_enabled',
            'web_rate_limit_enabled',
            'web_rate_limit_per_minute',
            'web_key_required',
        ):
            self.assertNotIn(key, current)
        self.assertNotIn('web_api_enabled', {name for name, *_ in SPECS})
        response = Client().post(
            '/api/ai/manage/settings/',
            data=json.dumps({'web_api_enabled': False}),
            content_type='application/json',
            HTTP_X_API_KEY=self.secret,
        )
        self.assertEqual(response.status_code, 400)
