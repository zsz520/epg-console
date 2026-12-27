import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from web.forms import XmltvFeedForm
from web.models import XmltvFeed
from web.xmltv_order import token


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class XmltvPriorityTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'xmltv-priority-admin', password='test'
        )
        self.feed = XmltvFeed.objects.create(
            name='优先级来源',
            url='https://example.test/priority.xml',
            priority=7,
        )
        self.client.force_login(self.admin)

    def test_admin_lists_and_edits_priority(self):
        changelist = self.client.get('/admin/web/xmltvfeed/')
        self.assertEqual(changelist.status_code, 200)
        self.assertContains(changelist, 'form-0-priority')
        self.assertContains(changelist, 'value="7"')
        self.assertContains(changelist, 'xmltv-order-data')
        self.assertContains(changelist, 'xmltv-drag-handle')
        self.assertContains(changelist, '/admin/xmltv/reorder/')

        change = self.client.get(
            reverse('admin:web_xmltvfeed_change', args=[self.feed.pk])
        )
        self.assertEqual(change.status_code, 200)
        self.assertContains(change, 'name="priority"')
        self.assertContains(change, 'value="7"')

    def test_legacy_form_without_priority_preserves_value(self):
        form = XmltvFeedForm({
            'name': '优先级来源',
            'url': 'https://example.test/priority.xml',
            'enabled': 'on',
            'diyp_fallback_enabled': 'on',
            'schedule_mode': 'inherit',
            'schedule_times': '',
            'schedule_interval_value': '',
            'schedule_interval_unit': '3600',
        }, instance=self.feed)

        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual(saved.priority, 7)

    def test_reorder_endpoint_updates_priorities_and_rejects_stale_token(self):
        second = XmltvFeed.objects.create(
            name='第二来源',
            url='https://example.test/second.xml',
            priority=20,
        )
        third = XmltvFeed.objects.create(
            name='第三来源',
            url='https://example.test/third.xml',
            priority=30,
        )
        ids = [self.feed.pk, second.pk, third.pk]
        signed = token(self.admin, ids)

        response = self.client.post(
            reverse('admin:xmltv-reorder'),
            data=json.dumps({'token': signed, 'ids': list(reversed(ids))}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200, response.content)
        self.feed.refresh_from_db()
        second.refresh_from_db()
        third.refresh_from_db()
        self.assertEqual(self.feed.priority, 30)
        self.assertEqual(second.priority, 20)
        self.assertEqual(third.priority, 10)
        self.assertEqual(
            response.json()['priorities'],
            {str(third.pk): 10, str(second.pk): 20, str(self.feed.pk): 30},
        )

        stale = self.client.post(
            reverse('admin:xmltv-reorder'),
            data=json.dumps({'token': signed, 'ids': ids}),
            content_type='application/json',
        )
        self.assertEqual(stale.status_code, 409)
