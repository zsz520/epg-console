from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from web.models import ChangeSet, Channel
from web.runtime_config import get_config


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class ChannelAliasManagementTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'alias-admin', password='test'
        )
        config = get_config()
        config.options = {
            **(config.options or {}),
            'diyp_regex_enabled': True,
        }
        config.save()
        self.first = self.make_channel('CCTV1', '央视')
        self.second = self.make_channel('北京卫视', '卫视')

    def make_channel(self, name, group, *, pattern='', enabled=True):
        return Channel.objects.create(
            name=name,
            tvg_name=name,
            tvg_id=name,
            sort=group,
            source='cctv',
            channel_id=f'<cctv:{name}>',
            ineed=1 if enabled else 0,
            has_epg=1 if enabled else 0,
            patten=pattern,
        )

    def test_page_lists_every_channel_and_sidebar_entry(self):
        self.first.patten = r'^(CCTV|央视)1(?:\D|$)'
        self.first.save(update_fields=['patten'])
        self.client.force_login(self.admin)

        response = self.client.get('/admin/channel-aliases/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '别名管理')
        self.assertContains(response, 'CCTV1')
        self.assertContains(response, '北京卫视')
        self.assertContains(response, r'^(CCTV|央视)1(?:\D|$)')
        self.assertContains(response, f'pattern_{self.first.pk}')
        self.assertContains(response, f'pattern_{self.second.pk}')
        self.assertContains(response, '全部频道')
        self.assertContains(response, '保存全部修改')

        dashboard = self.client.get('/admin/')
        self.assertContains(dashboard, '别名管理')
        self.assertContains(dashboard, '/admin/channel-aliases/')

    def test_bulk_save_updates_all_patterns_and_records_history(self):
        self.client.force_login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post('/admin/channel-aliases/', {
                f'pattern_{self.first.pk}': r'^(?:CCTV|央视)1(?:\D|$)',
                f'pattern_{self.second.pk}': r'^北京卫视(?:高清|4K)?$',
            })

        self.assertEqual(response.status_code, 302)
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.patten, r'^(?:CCTV|央视)1(?:\D|$)')
        self.assertEqual(self.second.patten, r'^北京卫视(?:高清|4K)?$')
        history = ChangeSet.objects.get(title='/admin/channel-aliases/')
        self.assertTrue(any(
            entry.get('after', {}).get('patten') == r'^北京卫视(?:高清|4K)?$'
            for entry in history.entries
        ))

    def test_invalid_pattern_prevents_any_change_and_preserves_input(self):
        self.first.patten = 'old-pattern'
        self.first.save(update_fields=['patten'])
        self.client.force_login(self.admin)

        response = self.client.post('/admin/channel-aliases/', {
            f'pattern_{self.first.pk}': 'new-pattern',
            f'pattern_{self.second.pk}': '[',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '正则语法错误')
        self.assertContains(response, 'aria-invalid="true"')
        self.assertContains(response, 'value="new-pattern"')
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.patten, 'old-pattern')
        self.assertEqual(self.second.patten, '')
        self.assertFalse(ChangeSet.objects.exists())

    def test_partial_post_and_clear_preserve_other_channels(self):
        self.second.patten = 'keep-pattern'
        self.second.save(update_fields=['patten'])
        self.client.force_login(self.admin)

        self.client.post('/admin/channel-aliases/', {
            f'pattern_{self.first.pk}': r'^CCTV1$',
        })
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertEqual(self.first.patten, r'^CCTV1$')
        self.assertEqual(self.second.patten, 'keep-pattern')

        self.client.post('/admin/channel-aliases/', {
            f'pattern_{self.first.pk}': '',
            f'pattern_{self.second.pk}': 'keep-pattern',
        })
        self.first.refresh_from_db()
        self.assertEqual(self.first.patten, '')

    def test_view_permission_and_disabled_regex_banner(self):
        viewer = get_user_model().objects.create_user(
            'alias-viewer', is_staff=True, password='test'
        )
        viewer.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='web', codename='view_channel'
        ))
        self.client.force_login(viewer)
        self.assertEqual(self.client.get('/admin/channel-aliases/').status_code, 200)
        self.assertEqual(self.client.post('/admin/channel-aliases/', {
            f'pattern_{self.first.pk}': 'x',
        }).status_code, 403)

        config = get_config()
        config.options = {**(config.options or {}), 'diyp_regex_enabled': False}
        config.save()
        self.client.force_login(self.admin)
        page = self.client.get('/admin/channel-aliases/')
        self.assertContains(page, 'DIYP 正则匹配当前在设置中心关闭')
