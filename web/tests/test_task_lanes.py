from django.test import TestCase

from web.models import Task, XmltvFeed
from web.options import options
from web.runtime_config import get_config
from web.tasks import (
    CATALOG_KINDS,
    CRAWL_KINDS,
    EXPORT_KINDS,
    LOGO_KINDS,
    MAINTENANCE_KINDS,
    NOTIFY_KINDS,
    XMLTV_KINDS,
    claim_next_task,
    enqueue,
    _task_timeout,
)


class TaskLaneTests(TestCase):
    def test_short_task_claims_while_crawl_is_running(self):
        Task.objects.create(kind='epg', status='running')
        backup = Task.objects.create(kind='backup')
        claimed = claim_next_task(MAINTENANCE_KINDS)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, backup.pk)

    def test_independent_lanes_do_not_wait_for_each_other(self):
        Task.objects.create(kind='epg', status='running')
        logo = Task.objects.create(kind='logo')
        notify = Task.objects.create(kind='notify')
        xml = Task.objects.create(kind='xml')
        self.assertEqual(claim_next_task(LOGO_KINDS).pk, logo.pk)
        self.assertEqual(claim_next_task(NOTIFY_KINDS).pk, notify.pk)
        self.assertEqual(claim_next_task(EXPORT_KINDS).pk, xml.pk)

    def test_catalog_and_xmltv_run_without_waiting_for_epg(self):
        Task.objects.create(kind='epg', status='running')
        catalog = Task.objects.create(kind='catalog')
        xmltv = Task.objects.create(kind='xmltv')
        self.assertEqual(claim_next_task(CATALOG_KINDS).pk, catalog.pk)
        self.assertEqual(claim_next_task(XMLTV_KINDS).pk, xmltv.pk)

    def test_export_lane_runs_xml_before_push(self):
        Task.objects.create(kind='push')
        xml = Task.objects.create(kind='xml')
        claimed = claim_next_task(EXPORT_KINDS)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, xml.pk)
        self.assertEqual(Task.objects.get(pk=xml.pk).status, 'running')

    def test_running_push_keeps_one_follow_up_queued(self):
        Task.objects.create(kind='push', status='running')
        follow_up, created = enqueue('push', params={'trigger_task': 7})
        self.assertTrue(created)
        duplicate, created_again = enqueue('push', params={'trigger_task': 8})
        self.assertFalse(created_again)
        self.assertEqual(duplicate.pk, follow_up.pk)

    def test_exclusive_task_waits_for_running_and_blocks_new_work(self):
        backup = Task.objects.create(kind='backup', status='running')
        restore = Task.objects.create(kind='restore')
        self.assertIsNone(claim_next_task(CRAWL_KINDS))
        self.assertIsNone(claim_next_task(EXPORT_KINDS))
        self.assertIsNone(claim_next_task(MAINTENANCE_KINDS))
        Task.objects.filter(pk=backup.pk).update(status='success')
        claimed = claim_next_task(CRAWL_KINDS)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, restore.pk)

    def test_full_epg_still_precedes_automatic_retry(self):
        Task.objects.create(kind='retry', params={'automatic': True})
        full = Task.objects.create(kind='epg')
        claimed = claim_next_task(CRAWL_KINDS)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, full.pk)

    def test_xmltv_batch_timeout_scales_with_feed_count(self):
        config = get_config()
        config.options = {
            **(config.options or {}),
            'xmltv_task_timeout_seconds': 600,
            'xmltv_source_timeout_seconds': 120,
            'source_concurrency': 3,
        }
        config.save()
        feeds = [
            XmltvFeed.objects.create(
                name=f'feed-{index}',
                url=f'https://example.test/{index}.xml',
                enabled=True,
            )
            for index in range(14)
        ]
        task = Task.objects.create(kind='xmltv', params={'automatic': True})
        self.assertEqual(_task_timeout(task, options(config), config), 900)
        single = Task.objects.create(
            kind='xmltv',
            params={'automatic': True, 'feed_ids': [feeds[0].pk]},
        )
        self.assertEqual(_task_timeout(single, options(config), config), 600)
