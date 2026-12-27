from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from web.forms import XmltvFeedForm
from web.models import XmltvFeed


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
