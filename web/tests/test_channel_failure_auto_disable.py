import datetime
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from web.models import Channel, ChannelFailureDay, Task
from web.options import options
from web.runtime_config import get_config


class ChannelFailureAutoDisableTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.config = get_config()
        self.config.options = {
            'auto_disable_failed_channels': True,
            'auto_disable_failure_days': 3,
            'auto_disable_failure_count': 2,
            'auto_disable_empty_channels': False,
            'crawl_days': 2,
            'retries': 1,
        }
        self.config.save()
        self.channel = Channel.objects.create(
            name='失败停用测试', tvg_name='failure-auto-test',
            tvg_id='failure-auto-test', sort='测试', source='cctv',
            channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        )

    def when(self, day):
        return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))

    def fail(self, day, times=1):
        from web.channel_failure_disable import record
        for _ in range(times):
            record(self.channel, False, self.when(day))

    def test_three_consecutive_days_with_daily_streak_disable_channel(self):
        from web.channel_failure_disable import evaluate
        for offset in (2, 1, 0):
            self.fail(self.today - datetime.timedelta(days=offset), 2)
        with patch('web.tasks.enqueue') as enqueue:
            self.assertEqual(evaluate(self.today), 1)
            enqueue.assert_called_once_with('xml')
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.has_epg, 0)
        task = Task.objects.get(params__has_key='auto_disabled_channel')
        self.assertIn('连续 3 个自然日', task.summary)
        self.assertIn('每日至少连续 2 次抓取失败', task.summary)
        self.assertFalse(ChannelFailureDay.objects.filter(channel=self.channel).exists())

    def test_success_breaks_current_day_streak_before_disable(self):
        from web.channel_failure_disable import evaluate, record
        for offset in (2, 1, 0):
            self.fail(self.today - datetime.timedelta(days=offset), 2)
        record(self.channel, True, self.when(self.today))
        self.assertEqual(evaluate(self.today), 0)
        row = ChannelFailureDay.objects.get(channel=self.channel, day=self.today)
        self.assertEqual(row.consecutive_failures, 0)
        self.assertEqual(row.max_consecutive_failures, 2)
        self.fail(self.today, 2)
        with patch('web.tasks.enqueue'):
            self.assertEqual(evaluate(self.today), 1)

    def test_missing_day_or_short_daily_streak_does_not_disable(self):
        from web.channel_failure_disable import evaluate
        self.fail(self.today - datetime.timedelta(days=3), 2)
        self.fail(self.today - datetime.timedelta(days=1), 2)
        self.fail(self.today, 2)
        self.assertEqual(evaluate(self.today), 0)
        ChannelFailureDay.objects.all().delete()
        for offset in (2, 1, 0):
            self.fail(self.today - datetime.timedelta(days=offset), 1)
        self.assertEqual(evaluate(self.today), 0)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.has_epg, 1)

    def test_record_outcomes_merges_one_attempt_and_partial_success_wins(self):
        from web.channel_failure_disable import record_outcomes
        self.assertEqual(record_outcomes([
            (self.channel, False), (self.channel, False),
        ], self.when(self.today)), 1)
        row = ChannelFailureDay.objects.get(channel=self.channel, day=self.today)
        self.assertEqual(row.consecutive_failures, 1)
        self.assertEqual(row.attempts, 1)
        self.assertEqual(record_outcomes([
            (self.channel, False), (self.channel, True),
        ], self.when(self.today)), 1)
        row.refresh_from_db()
        self.assertEqual(row.consecutive_failures, 0)
        self.assertEqual(row.attempts, 2)

    def test_record_outcomes_evaluates_immediately_at_threshold(self):
        from web.channel_failure_disable import record_outcomes
        self.config.options.update({
            'auto_disable_failure_days': 1,
            'auto_disable_failure_count': 1,
        })
        self.config.save()
        with patch('web.tasks.enqueue'):
            record_outcomes([(self.channel, False)], self.when(self.today))
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.has_epg, 0)

    def test_disabled_rule_does_not_record_evidence(self):
        from web.channel_failure_disable import evaluate, record
        self.config.options['auto_disable_failed_channels'] = False
        self.config.save()
        self.assertFalse(record(self.channel, False, self.when(self.today)))
        self.assertEqual(evaluate(self.today), 0)
        self.assertFalse(ChannelFailureDay.objects.exists())

    def test_mapping_change_or_reenable_resets_failure_evidence(self):
        from web.channel_failure_disable import record
        record(self.channel, False, self.when(self.today))
        self.assertTrue(ChannelFailureDay.objects.filter(channel=self.channel).exists())
        self.channel.channel_id = '<cctv:cctv2>'
        self.channel.save()
        self.assertFalse(ChannelFailureDay.objects.filter(channel=self.channel).exists())
        record(self.channel, False, self.when(self.today))
        self.channel.has_epg = 0
        self.channel.save()
        self.channel.has_epg = 1
        self.channel.save()
        self.assertFalse(ChannelFailureDay.objects.filter(channel=self.channel).exists())

    def test_task_runner_counts_one_channel_attempt_for_multiple_dates(self):
        from web.task_runner import main
        task = Task.objects.create(
            kind='epg', status='running', started_at=self.when(self.today),
            params={'channel_ids': [self.channel.pk]},
        )

        def run_jobs(jobs, timeout, callback, **kwargs):
            for index, (_, label, _operation) in enumerate(jobs):
                callback(index, label, {
                    'epgs': [], 'msg': '上游失败', 'ban': 0, 'source': 'cctv',
                }, '', 0)

        with patch('web.task_runner._epg_target_dates', return_value=[
                    self.today, self.today + datetime.timedelta(days=1)]), \
                patch('web.task_runner._supports_target_date', return_value=True), \
                patch('web.source_concurrency.channel_job', return_value=lambda: None), \
                patch('web.source_concurrency.run_jobs', side_effect=run_jobs), \
                patch('crawl.crawl.gen_xml', return_value=(0, '/tmp/unused.xml')), \
                patch('web.xml_output.compress_xml'), \
                patch('crawl.crawl.gen_test_m3u'):
            main(task.pk)
        row = ChannelFailureDay.objects.get(channel=self.channel, day=self.today)
        self.assertEqual(row.consecutive_failures, 1)
        self.assertEqual(row.attempts, 1)


class ChannelFailureAutoDisableSettingsTests(TestCase):
    def setUp(self):
        self.config = get_config()

    def form(self, **data):
        from web.settings_form import SettingsForm
        return SettingsForm(data={
            'task_timeout_seconds': self.config.task_timeout_seconds,
            'source_timeout_seconds': self.config.source_timeout_seconds,
            **data,
        }, instance=self.config)

    def test_defaults_are_three_days_and_three_failures_per_day(self):
        self.assertFalse(options()['auto_disable_failed_channels'])
        self.assertEqual(options()['auto_disable_failure_days'], 3)
        self.assertEqual(options()['auto_disable_failure_count'], 3)

    def test_save_persists_and_turning_on_clears_old_evidence(self):
        Channel.objects.create(
            name='旧证据', tvg_name='old-evidence', tvg_id='old-evidence',
            sort='测试', source='cctv', channel_id='<cctv:cctv1>', ineed=1, has_epg=1,
        )
        ChannelFailureDay.objects.create(
            channel=Channel.objects.get(), day=timezone.localdate(),
            consecutive_failures=3, max_consecutive_failures=3,
        )
        form = self.form(
            _auto_disable_failure_version='1',
            auto_disable_failed_channels='on',
            auto_disable_failure_days='4',
            auto_disable_failure_count='5',
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.config.refresh_from_db()
        self.assertTrue(self.config.options['auto_disable_failed_channels'])
        self.assertEqual(self.config.options['auto_disable_failure_days'], 4)
        self.assertEqual(self.config.options['auto_disable_failure_count'], 5)
        self.assertFalse(ChannelFailureDay.objects.exists())

    def test_old_form_preserves_saved_rule_values(self):
        self.config.options = {
            'auto_disable_failed_channels': True,
            'auto_disable_failure_days': 4,
            'auto_disable_failure_count': 5,
        }
        self.config.save()
        form = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data['auto_disable_failed_channels'])
        self.assertEqual(form.cleaned_data['auto_disable_failure_days'], 4)
        self.assertEqual(form.cleaned_data['auto_disable_failure_count'], 5)

    def test_invalid_ranges_are_rejected(self):
        for data in (
            {'auto_disable_failure_days': '0'},
            {'auto_disable_failure_days': '32'},
            {'auto_disable_failure_count': '0'},
            {'auto_disable_failure_count': '1001'},
        ):
            payload = {
                '_auto_disable_failure_version': '1',
                'auto_disable_failed_channels': 'on',
                'auto_disable_failure_days': '3',
                'auto_disable_failure_count': '3',
            }
            payload.update(data)
            form = self.form(**payload)
            self.assertFalse(form.is_valid(), data)
