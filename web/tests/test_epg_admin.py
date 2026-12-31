import datetime

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from web.models import Epg


STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
    },
}


@override_settings(STORAGES=STATIC)
class EpgAdminDateHierarchyTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            'epg-admin', password='test'
        )
        self.client.force_login(self.admin)
        self.today = datetime.date(2026, 12, 20)
        self.start = timezone.make_aware(
            datetime.datetime.combine(self.today, datetime.time(8))
        )
        for offset in range(2):
            Epg.objects.create(
                channel_id='1',
                program_date=self.today + datetime.timedelta(days=offset),
                starttime=self.start + datetime.timedelta(days=offset),
                endtime=self.start + datetime.timedelta(days=offset, hours=1),
                title=f'节目{offset + 1}',
                descr='',
                source='cctv',
            )

    def test_date_hierarchy_links_and_day_filter(self):
        response = self.client.get('/admin/web/epg/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'program_date__day={self.today.day}',
        )

        day = self.today + datetime.timedelta(days=1)
        filtered = self.client.get('/admin/web/epg/', {
            'program_date__year': day.year,
            'program_date__month': day.month,
            'program_date__day': day.day,
        })
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(filtered.context['cl'].result_count, 1)
        self.assertEqual(
            filtered.context['cl'].result_list[0].title,
            '节目2',
        )
