import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from web.models import Channel_list, XmltvFeed
from web.xmltv import history_path


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class XmltvAdminDeleteTests(TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix='xmltv-admin-delete-'))
        self.override = override_settings(DATA_DIR=self.data)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(shutil.rmtree, self.data, True)
        self.admin = get_user_model().objects.create_superuser(
            'xmltv-admin', password='test'
        )
        self.client.force_login(self.admin)

    def test_delete_feed_removes_history_and_keeps_catalog_inactive(self):
        feed = XmltvFeed.objects.create(
            name='待删除来源',
            url='https://example.test/feed.xml',
        )
        row = Channel_list.objects.create(
            source='xmltv',
            out_channel_id=f'{feed.pk}:channel-1',
            out_name='测试频道',
            normalized_name='测试频道',
            inner_channel_id=1,
            is_alive=1,
        )
        history = history_path(feed.pk)
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_bytes(b'history')

        response = self.client.post(
            reverse('admin:web_xmltvfeed_delete', args=[feed.pk]),
            {'post': 'yes'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(XmltvFeed.objects.filter(pk=feed.pk).exists())
        row.refresh_from_db()
        self.assertEqual(row.is_alive, 0)
        self.assertFalse(history.exists())
