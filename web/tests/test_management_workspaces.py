from collections import defaultdict
import datetime
import json
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from web.models import (AlertEvent, AlertState, CatalogChange, Channel, Channel_list, ChangeSet,
                        Epg, InspectionReport, SourceHealth, Task)
from web.runtime_config import get_config

STATIC = {'default':{'BACKEND':'django.core.files.storage.FileSystemStorage'},
          'staticfiles':{'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'}}


def channel(name='测试频道', identity='cctv1', **kwargs):
    return Channel.objects.create(name=name,tvg_name=name,tvg_id=name,source='cctv',
                                   channel_id=f'<cctv:{identity}>',sort='央视',ineed=1,has_epg=1,**kwargs)


@override_settings(STORAGES=STATIC)
class PublicColumnTests(TestCase):
    def setUp(self):
        self.config=get_config()
        self.config.options={}
        self.config.save()
        channel()

    def form(self, **data):
        from web.settings_form import SettingsForm
        return SettingsForm({'task_timeout_seconds':3600,'source_timeout_seconds':120,**data},instance=self.config)

    def test_old_settings_form_preserves_columns_and_notification_switch(self):
        self.config.options.update(public_columns_desktop=['name','latest'],notification_enabled=True,
                                   notification_webhook_url='https://example.invalid/hook?token=private')
        self.config.save()
        form=self.form(_settings_full='1',_settings_version='8')
        self.assertTrue(form.is_valid(),form.errors)
        self.assertEqual(form.cleaned_data['public_columns_desktop'],['name','latest'])
        self.assertTrue(form.cleaned_data['notification_enabled'])

    def test_only_full_form_can_clear_omitted_schedule_switches(self):
        self.config.auto_crawl = self.config.crawl_on_start = True
        self.config.save()
        partial = self.form(site_name='只修改标题')
        self.assertTrue(partial.is_valid(), partial.errors)
        partial.save()
        self.assertTrue(self.config.auto_crawl and self.config.crawl_on_start)
        full = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(full.is_valid(), full.errors)
        full.save()
        self.assertFalse(self.config.auto_crawl or self.config.crawl_on_start)

    def test_columns_save_in_order_and_mobile_rendering(self):
        form=self.form(public_columns_desktop='latest\nname',public_columns_mobile='logo\nname')
        self.assertTrue(form.is_valid(),form.errors);form.save()
        result=self.client.get('/web/')
        self.assertEqual(result.status_code,200)
        self.assertEqual([c['key'] for c in result.context['public_columns_desktop']],['latest','name'])
        self.assertContains(result,'public-table-mobile')
        self.assertNotContains(result,'data-column="tvg_id"')

    def test_invalid_empty_duplicate_and_missing_name_are_rejected(self):
        for value in ('','logo','name\nname','name\nunknown'):
            form=self.form(public_columns_desktop=value)
            self.assertFalse(form.is_valid(),value)
            self.assertIn('public_columns_desktop',form.errors)

    def test_notification_configuration_validation_and_full_uncheck(self):
        for value in ('http://user:password@example.invalid/hook','https://example.invalid/#token'):
            self.assertFalse(self.form(notification_webhook_url=value).is_valid())
        self.assertFalse(self.form(notification_enabled='on').is_valid())
        form=self.form(_settings_full='1',_settings_version='8',_notification_version='1')
        self.assertTrue(form.is_valid(),form.errors)
        self.assertFalse(form.cleaned_data['notification_enabled'])

    def test_sparse_programme_notification_option_validates_and_preserves_old_forms(self):
        self.config.options['notification_sparse_programme_max'] = 3
        self.config.save()
        old = self.form(_settings_full='1', _settings_version='8')
        self.assertTrue(old.is_valid(), old.errors)
        self.assertEqual(old.cleaned_data['notification_sparse_programme_max'], 3)
        self.assertFalse(self.form(notification_sparse_programme_max=101).is_valid())

    def test_saved_webhook_is_write_only_and_explicitly_clearable(self):
        target = 'https://example.invalid/hook?token=not-for-page-source'
        self.config.options.update(notification_webhook_url=target, custom_option='preserve')
        self.config.save()
        self.client.force_login(get_user_model().objects.create_superuser('settings-admin'))
        self.assertNotContains(self.client.get('/admin/settings/'), 'not-for-page-source')
        form = self.form(notification_webhook_url='', site_name='改标题')
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(self.config.options['notification_webhook_url'], target)
        self.assertEqual(self.config.options['custom_option'], 'preserve')
        self.assertFalse(self.form(_clear_webhook='1', notification_enabled='on').is_valid())
        clear = self.form(notification_webhook_url='', _clear_webhook='1')
        self.assertTrue(clear.is_valid(), clear.errors)
        clear.save()
        self.assertEqual(self.config.options['notification_webhook_url'], '')


@override_settings(STORAGES=STATIC)
class ChangeHistoryTests(TransactionTestCase):
    reset_sequences=True

    def setUp(self):
        self.user=get_user_model().objects.create_superuser('history-admin',password='test')
        self.channel=channel()

    def test_save_and_bulk_edits_are_grouped_and_undo_preserves_other_fields(self):
        from web.change_history import capture, bulk_change, undo
        with capture(self.user,'批量编辑'):
            self.channel.name='改后名称';self.channel.save()
            query=Channel.objects.filter(pk=self.channel.pk)
            bulk_change(query,['sort'],lambda:query.update(sort='卫视'))
        record=ChangeSet.objects.get()
        self.assertEqual(len(record.entries),1)
        self.assertEqual(record.entries[0]['after'],{'name':'改后名称','sort':'卫视'})
        Channel.objects.filter(pk=self.channel.pk).update(remark='后来增加的备注')
        undo(record.pk,self.user)
        self.channel.refresh_from_db();record.refresh_from_db()
        self.assertEqual(self.channel.name,'测试频道');self.assertEqual(self.channel.sort,'央视')
        self.assertEqual(self.channel.remark,'后来增加的备注')
        self.assertIsNotNone(record.undone_at)
        self.assertEqual(ChangeSet.objects.count(),2)

    def test_undo_checks_all_objects_before_writing_and_cannot_repeat(self):
        from web.change_history import capture,undo
        second=channel('频道二','cctv2')
        with capture(self.user,'批量改名'):
            self.channel.name='一改';self.channel.save()
            second.name='二改';second.save()
        record=ChangeSet.objects.get()
        Channel.objects.filter(pk=second.pk).update(name='后续修改')
        with self.assertRaises(ValidationError):undo(record.pk,self.user)
        self.channel.refresh_from_db();self.assertEqual(self.channel.name,'一改')
        Channel.objects.filter(pk=second.pk).update(name='二改')
        undo(record.pk,self.user)
        with self.assertRaises(ValidationError):undo(record.pk,self.user)

    def test_rolled_back_changes_do_not_produce_history(self):
        from web.change_history import capture
        with capture(self.user,'回滚'):
            try:
                with transaction.atomic():
                    self.channel.name='不会提交';self.channel.save();raise ValueError
            except ValueError:pass
        self.assertEqual(ChangeSet.objects.count(),0)

    def test_partial_save_records_only_persisted_values(self):
        from web.change_history import capture
        with capture(self.user, '只保存备注'):
            self.channel.name = '未保存的名字'
            self.channel.remark = '已保存'
            self.channel.save(update_fields=['remark'])
        self.assertEqual(ChangeSet.objects.get().entries[0]['after'], {'remark': '已保存'})

    def test_last_program_date_is_recorded_and_undoable(self):
        from web.change_history import capture, undo
        old = self.channel.last_program_date
        new = old + datetime.timedelta(days=3)
        with capture(self.user, '修改最新节目日期'):
            self.channel.last_program_date = new
            self.channel.save()
        record = ChangeSet.objects.get()
        self.assertEqual(record.entries[0]['after']['last_program_date'], new.isoformat())
        undo(record.pk, self.user)
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.last_program_date, old)

    def test_history_search_matches_translated_operation_names(self):
        from web.change_history import capture
        with capture(self.user, f'/admin/web/channel/{self.channel.pk}/quick/'):
            self.channel.remark = '搜索测试'
            self.channel.save()
        self.client.force_login(self.user)
        response = self.client.get('/admin/changes/?q=快速编辑')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '快速编辑频道')

    def test_settings_undo_keeps_webhook_secret_out_of_history_and_preserves_it(self):
        from web.change_history import capture,undo
        config=get_config()
        with capture(self.user,'保存设置'):
            config.options={'site_name':'新标题','notification_webhook_url':'https://example.invalid/hook?token=secret123'};config.save()
        record=ChangeSet.objects.get()
        self.assertNotIn('secret123',json.dumps(record.entries))
        undo(record.pk,self.user);config.refresh_from_db()
        self.assertEqual(config.options['site_name'],'EPG 节目单')
        self.assertIn('secret123',config.options['notification_webhook_url'])

    def test_added_and_deleted_rows_are_logged_without_unsafe_undo(self):
        from web.change_history import capture,reversible
        with capture(self.user,'新增'):
            channel('新频道','cctv2')
        self.assertFalse(reversible(ChangeSet.objects.get()))

    def test_undo_mapping_also_restores_directory_associations(self):
        from web.change_history import capture,undo
        from web.catalog import sync_channel_links
        old=Channel_list.objects.create(source='cctv',out_channel_id='cctv1',out_name='旧目录',inner_channel_id=self.channel.pk)
        new=Channel_list.objects.create(source='cctv',out_channel_id='cctv2',out_name='新目录')
        with capture(self.user,'替换来源 ID'):
            self.channel.channel_id='<cctv:cctv2>';self.channel.save();sync_channel_links(self.channel)
        undo(ChangeSet.objects.get().pk,self.user)
        old.refresh_from_db();new.refresh_from_db()
        self.assertEqual(old.inner_channel_id,self.channel.pk)
        self.assertEqual(new.inner_channel_id,99999)

    def test_settings_undo_revalidates_cross_field_dependencies(self):
        from web.change_history import capture,undo
        config=get_config()
        config.options={'notification_enabled':True,'notification_webhook_url':'https://example.invalid/test'};config.save()
        with capture(self.user,'关闭通知'):
            config.options['notification_enabled']=False;config.save()
        record=ChangeSet.objects.get()
        config.options['notification_webhook_url']='';config.save()
        with self.assertRaises(ValidationError):undo(record.pk,self.user)
        config.refresh_from_db();self.assertFalse(config.options['notification_enabled'])

    def test_bulk_group_changes_are_recorded_and_undone_as_one_operation(self):
        from web.change_history import capture,undo
        from web.channel_groups import token_for,apply
        channel('另一个频道','cctv2')
        rows=list(Channel.objects.order_by('pk'))
        with capture(self.user,'批量分组'):
            apply(token_for(rows,self.user),self.user,{'mode':'append','sort':'湖南'})
        entry=ChangeSet.objects.get()
        self.assertEqual(len(entry.entries),2)
        undo(entry.pk,self.user)
        self.assertEqual(set(Channel.objects.values_list('sort',flat=True)),{'央视'})

    def test_permissions_and_middleware_capture(self):
        from web.change_history import capture,undo
        ordinary=get_user_model().objects.create_user('ordinary')
        with capture(self.user,'改名'):
            self.channel.name='已修改';self.channel.save()
        with self.assertRaises(PermissionDenied):undo(ChangeSet.objects.get().pk,ordinary)
        self.client.force_login(self.user)
        result=self.client.get('/admin/changes/')
        self.assertEqual(result.status_code,200)
        result=self.client.post('/admin/settings/',{'task_timeout_seconds':3600,'source_timeout_seconds':120,'site_name':'由网页修改'})
        self.assertEqual(result.status_code,302)
        self.assertTrue(ChangeSet.objects.filter(title='/admin/settings/').exists())


@override_settings(STORAGES=STATIC)
class ChannelInspectionTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('inspection-admin',password='test')
        get_config()

    def test_detects_mapping_logo_duplicates_and_missing_programmes(self):
        from web.channel_inspection import inspect
        first=channel('相同名称',patten='[')
        second=Channel.objects.create(name='相同名称',tvg_name='另一个名称',tvg_id='another',sort='卫视',
                               source='cctv',channel_id='<cctv:cctv2>',ineed=1,has_epg=1)
        Channel.objects.filter(pk=second.pk).update(channel_id='bad')
        Channel_list.objects.create(source='cctv',out_channel_id='cctv1',out_name='测试',is_alive=False)
        report=inspect(self.user)
        kinds={row['kind'] for row in report.issues}
        self.assertTrue({'mapping','logo','duplicate','regex','inactive','missing'}<=kinds)
        self.assertEqual(Channel.objects.get(pk=first.pk).patten,'[')

    def test_detects_raw_overlap_gap_invalid_time_and_missing_local_logo(self):
        from web.channel_inspection import inspect
        ch=channel(logo='/logo/nonexistent.png')
        day=timezone.localdate();start=timezone.make_aware(datetime.datetime.combine(day,datetime.time.min))
        for begin,end in ((0,60),(30,120),(180,None)):
            Epg.objects.create(channel_id=str(ch.pk),program_date=day,starttime=start+datetime.timedelta(minutes=begin),
                               endtime=start+datetime.timedelta(minutes=end) if end else None,title='真实节目',source='cctv')
        report=inspect(self.user)
        self.assertTrue({'overlap','gap','invalid_time','logo_file'}<={row['kind'] for row in report.issues})

    def test_missing_end_on_last_programme_does_not_create_false_gap(self):
        from web.channel_inspection import inspect
        ch=channel()
        day=timezone.localdate()
        start=timezone.make_aware(datetime.datetime.combine(day,datetime.time.min))
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day, starttime=start,
            endtime=start+datetime.timedelta(hours=23),
            title='全天节目', source='cctv',
        )
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=start+datetime.timedelta(hours=23), endtime=None,
            title='末档节目', source='cctv',
        )
        report=inspect(self.user)
        kinds={row['kind'] for row in report.issues}
        self.assertIn('invalid_time', kinds)
        self.assertNotIn('gap', kinds)

    def test_invalid_times_are_marked_fixed_when_output_repairs_them(self):
        from web.channel_inspection import inspect

        ch = channel('时间自动修复', 'auto-fix-time')
        day = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=start + datetime.timedelta(hours=10),
            endtime=start + datetime.timedelta(hours=9),
            title='结束早于开始', descr='', source='cctv',
        )
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=start + datetime.timedelta(hours=23, minutes=59),
            endtime=None, title='缺少结束时间', descr='', source='cctv',
        )
        report = inspect(self.user)
        invalid = next(
            row for row in report.issues
            if row['channel_id'] == ch.pk and row['kind'] == 'invalid_time'
        )
        self.assertTrue(invalid['fixed'])
        self.assertIn('2 条', invalid['message'])
        self.assertIn('自动补全修复', invalid['message'])
        self.assertNotIn('节目时间无效', report.summary)

    def test_invalid_times_stay_active_when_split_midnight_is_disabled(self):
        from web.channel_inspection import inspect

        config = get_config()
        config.split_midnight = False
        config.save()
        ch = channel('时间未修复', 'no-split-time')
        day = timezone.localdate()
        start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=start + datetime.timedelta(hours=23, minutes=59),
            endtime=None, title='缺少结束时间', descr='', source='cctv',
        )
        report = inspect(self.user)
        invalid = next(
            row for row in report.issues
            if row['channel_id'] == ch.pk and row['kind'] == 'invalid_time'
        )
        self.assertFalse(invalid['fixed'])
        self.assertIn('仍有 1 条未修复', invalid['message'])
        self.assertIn('节目时间无效', report.summary)

    def test_scope_and_selected_recrawl_are_permission_checked(self):
        ch=channel();get_config().save()
        self.client.force_login(self.user)
        result=self.client.post('/admin/channel-inspection/',{'scope':'enabled'})
        self.assertEqual(result.status_code,302)
        report=InspectionReport.objects.get()
        with patch('web.tasks.enqueue',return_value=(Task(pk=123),True)) as queue:
            result=self.client.post('/admin/channel-inspection/',{'action':'crawl','report':report.pk,'channel_ids':[ch.pk]})
            self.assertEqual(result.status_code,302)
            self.assertEqual(queue.call_args.kwargs['params']['channel_ids'],[ch.pk])
        with patch('web.tasks.enqueue') as queue:
            self.client.post('/admin/channel-inspection/',{'action':'crawl','report':report.pk,'channel_ids':[99999]})
            queue.assert_not_called()

    def test_restart_keeps_inspection_filters_and_opens_new_report(self):
        channel()
        get_config().save()
        old_report = InspectionReport.objects.create(
            user=self.user,
            day=timezone.localdate(),
            channel_count=1,
            issues=[],
        )
        self.client.force_login(self.user)
        response = self.client.post(
            '/admin/channel-inspection/?report={}&q=missing&kind=missing'
            '&per_page=25&page=2'.format(old_report.pk),
            {'scope': 'enabled'},
        )
        report = InspectionReport.objects.exclude(pk=old_report.pk).get()
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response['Location'])
        self.assertEqual(location.path, '/admin/channel-inspection/')
        self.assertEqual(location.fragment, '')
        self.assertEqual(parse_qs(location.query), {
            'q': ['missing'],
            'kind': ['missing'],
            'per_page': ['25'],
            'report': [str(report.pk)],
        })

    def test_bad_logo_url_does_not_abort_other_inspection_results(self):
        from web.channel_inspection import inspect
        channel(logo='http://[')
        report=inspect(self.user)
        self.assertIn('logo',{row['kind'] for row in report.issues})

    def test_inspection_marks_projected_overlaps_fixed_and_keeps_examples_accurate(self):
        from web.channel_inspection import inspect

        day = timezone.localdate()
        midnight = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))

        def add(ch, start, minutes, title, source='cctv'):
            Epg.objects.create(
                channel_id=str(ch.pk),
                program_date=timezone.localtime(start).date(),
                starttime=start,
                endtime=start + datetime.timedelta(minutes=minutes),
                title=title,
                descr='',
                source=source,
            )

        meizhou = channel('梅州新闻综合', 'meizhou')
        add(meizhou, midnight - datetime.timedelta(minutes=72), 120, '梅州综合')
        add(meizhou, midnight, 15, '重播梅州新闻联播')
        add(meizhou, midnight + datetime.timedelta(minutes=15), 25, '重播全省新闻联播')
        add(meizhou, midnight + datetime.timedelta(minutes=40), 440, '明晚节目预告')

        macau = channel('澳视葡文', 'macau')
        add(macau, midnight - datetime.timedelta(minutes=20), 830, 'RTPi Directo')
        add(macau, midnight + datetime.timedelta(hours=10, minutes=30), 35, 'Conferência de Imprensa')
        add(macau, midnight + datetime.timedelta(hours=11, minutes=5), 145, 'RTPi Directo')

        jiangsu = channel('江苏体育休闲', 'jiangsu')
        add(jiangsu, midnight - datetime.timedelta(minutes=1), 16, '静屏')
        add(jiangsu, midnight + datetime.timedelta(minutes=15), 25, '勇往直前乐拍拍')

        report = inspect(self.user)
        overlaps = {
            row['channel_id']: row
            for row in report.issues
            if row['kind'] == 'overlap'
        }
        self.assertTrue(overlaps[meizhou.pk]['fixed'])
        self.assertIn('3 处', overlaps[meizhou.pk]['message'])
        self.assertTrue(overlaps[macau.pk]['fixed'])
        self.assertIn('2 处', overlaps[macau.pk]['message'])
        self.assertNotIn(jiangsu.pk, overlaps)
        self.assertNotIn('节目时间重叠', report.summary)
        cross = [
            row for row in report.issues
            if row['channel_id'] == jiangsu.pk and row['kind'] == 'cross_midnight'
        ]
        self.assertEqual(len(cross), 1)
        self.assertIn('1 条节目跨越午夜', cross[0]['message'])

        self.client.force_login(self.user)
        response = self.client.get(
            f'/admin/channel-inspection/?report={report.pk}&fixed=1'
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '已修复')
        self.assertContains(response, '梅州新闻综合')
        self.assertContains(response, '澳视葡文')
        self.assertNotContains(response, '江苏体育休闲')

    def test_overlap_stays_active_when_output_does_not_crop_it(self):
        from web.channel_inspection import inspect

        config = get_config()
        config.split_midnight = False
        config.save()
        day = timezone.localdate()
        midnight = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
        ch = channel('未裁剪重叠', 'no-crop')
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=midnight, endtime=midnight + datetime.timedelta(hours=1),
            title='节目一', descr='', source='cctv',
        )
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=midnight + datetime.timedelta(minutes=30),
            endtime=midnight + datetime.timedelta(hours=2),
            title='节目二', descr='', source='cctv',
        )
        report = inspect(self.user)
        overlap = next(
            row for row in report.issues
            if row['channel_id'] == ch.pk and row['kind'] == 'overlap'
        )
        self.assertFalse(overlap['fixed'])
        self.assertIn('未修复', overlap['message'])
        self.assertIn('节目时间重叠', report.summary)

    def test_inspection_reports_missing_epg_category_and_duplicate_mapping(self):
        from web.channel_inspection import inspect

        no_epg = Channel.objects.create(
            name='未开节目表', tvg_name='未开节目表', tvg_id='未开节目表',
            sort='央视', source='cctv', channel_id='<cctv:no-epg>',
            ineed=1, has_epg=0,
        )
        no_category = channel('无分类频道', 'no-category')
        Channel.objects.filter(pk=no_category.pk).update(sort='')
        duplicate_one = channel('重复映射一', 'same-source')
        duplicate_two = channel('重复映射二', 'same-source')
        report = inspect(self.user)
        by_channel = defaultdict(list)
        for row in report.issues:
            by_channel[row['channel_id']].append(row['kind'])
        self.assertIn('no_epg', by_channel[no_epg.pk])
        self.assertIn('no_category', by_channel[no_category.pk])
        self.assertIn('mapping_duplicate', by_channel[duplicate_one.pk])
        self.assertIn('mapping_duplicate', by_channel[duplicate_two.pk])

    def test_disabled_empty_source_is_not_flagged_as_mapping_error(self):
        from web.channel_inspection import inspect

        disabled = Channel.objects.create(
            name='停用无来源', tvg_name='disabled-empty', tvg_id='disabled-empty',
            sort='央视', source='', channel_id='', ineed=0, has_epg=0,
        )
        report = inspect(self.user, 'all')
        kinds = {
            row['kind'] for row in report.issues
            if row['channel_id'] == disabled.pk
        }
        self.assertNotIn('mapping', kinds)
        self.assertNotIn('source', kinds)


@override_settings(STORAGES=STATIC)
class CatalogChangeTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_superuser('catalog-change-admin',password='test')

    def refresh(self, rows):
        from web.catalog import refresh_catalog
        return refresh_catalog('cctv',[{'name':name,'id':[identity]} for identity,name in rows])

    def test_confirm_redirect_preserves_catalog_filters(self):
        from web.catalog_changes import preview
        self.refresh([('one', '一台')])
        event = CatalogChange.objects.get()
        _, token = preview([event.pk], 'dismiss', self.user)
        self.client.force_login(self.user)
        response = self.client.post(
            '/admin/catalog-changes/?source=cctv&kind=added&status=pending'
            '&per_page=25&page=2',
            {
                'action': 'confirm',
                'token': token,
                'confirmed': 'on',
            },
        )
        event.refresh_from_db()
        self.assertEqual(event.status, 'dismissed')
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response['Location'])
        self.assertEqual(location.path, '/admin/catalog-changes/')
        self.assertEqual(parse_qs(location.query), {
            'source': ['cctv'],
            'kind': ['added'],
            'status': ['pending'],
            'per_page': ['25'],
            'page': ['2'],
        })

    def test_refresh_reports_new_renamed_removed_returned_and_unique_id_candidate(self):
        self.refresh([('one','一台'),('two','二台'),('three','三台')]);CatalogChange.objects.all().delete()
        self.refresh([('newone','一台'),('two','二台改名'),('four','四台')])
        self.assertEqual(set(CatalogChange.objects.values_list('kind',flat=True)),{'id_changed','renamed','removed','added'})
        count=CatalogChange.objects.count()
        self.refresh([('newone','一台'),('two','二台改名'),('four','四台')])
        self.assertEqual(CatalogChange.objects.count(),count)
        self.refresh([('newone','一台'),('two','二台改名'),('four','四台'),('three','三台')])
        self.assertTrue(CatalogChange.objects.filter(kind='returned').exists())

    def test_ambiguous_names_do_not_create_id_change_candidates(self):
        self.refresh([('a','同名'),('b','同名')]);CatalogChange.objects.all().delete()
        self.refresh([('c','同名')])
        self.assertFalse(CatalogChange.objects.filter(kind='id_changed').exists())

    def test_an_unchanged_namesake_also_prevents_id_pairing(self):
        self.refresh([('a', '同名'), ('b', '同名')])
        CatalogChange.objects.all().delete()
        self.refresh([('b', '同名'), ('c', '同名')])
        self.assertCountEqual(CatalogChange.objects.values_list('kind', flat=True), ['added', 'removed'])

    def test_old_id_returning_invalidates_confirm_even_if_new_id_still_exists(self):
        from web.catalog_changes import preview, apply
        self.refresh([('old', '原频道')])
        ch = channel('原频道', 'old')
        self.refresh([('new', '原频道')])
        event = CatalogChange.objects.get(kind='id_changed')
        _, token = preview([event.pk], 'replace_ids', self.user)
        self.refresh([('old', '原频道'), ('new', '原频道')])
        with self.assertRaises(ValidationError):
            apply(token, self.user)
        ch.refresh_from_db()
        self.assertEqual(ch.channel_id, '<cctv:old>')

    def test_two_new_ids_for_one_old_id_cannot_apply_as_one_batch(self):
        from web.catalog_changes import preview
        channel('原频道', 'dup-old')
        Channel_list.objects.create(source='cctv', out_channel_id='dup-old',
                                    out_name='原频道', is_alive=False)
        for identity in ('dup-new-1', 'dup-new-2'):
            Channel_list.objects.create(source='cctv', out_channel_id=identity,
                                        out_name='原频道', is_alive=True)
            CatalogChange.objects.create(source='cctv', kind='id_changed',
                                         old_id='dup-old', new_id=identity,
                                         old_name='原频道', new_name='原频道')
        ids = list(CatalogChange.objects.values_list('pk', flat=True))
        with self.assertRaises(ValidationError):
            preview(ids, 'replace_ids', self.user)

    def test_replacing_id_requires_preview_and_rejects_stale_channel_changes(self):
        from web.catalog_changes import preview,apply
        self.refresh([('old','原频道')]);CatalogChange.objects.all().delete()
        ch=channel('原频道','old')
        self.refresh([('new','原频道')])
        event=CatalogChange.objects.get(kind='id_changed')
        _,token=preview([event.pk],'replace_ids',self.user)
        ch.remark='预览后修改';ch.save()
        with self.assertRaises(ValidationError):apply(token,self.user)
        _,token=preview([event.pk],'replace_ids',self.user)
        with self.captureOnCommitCallbacks(execute=True):apply(token,self.user)
        ch.refresh_from_db();self.assertEqual(ch.channel_id,'<cctv:new>')
        self.assertEqual(ch.tvg_id,'原频道')
        with self.assertRaises(ValidationError):apply(token,self.user)

    def test_renames_do_not_change_ids_and_added_channels_use_existing_planner(self):
        from web.catalog_changes import preview,apply
        self.refresh([('one','一台')]);CatalogChange.objects.all().delete()
        ch=channel('一台','one')
        self.refresh([('one','一台新名'),('two','新增二台')])
        event=CatalogChange.objects.get(kind='renamed')
        _,token=preview([event.pk],'sync_names',self.user)
        apply(token,self.user);ch.refresh_from_db()
        self.assertEqual(ch.name,'一台新名');self.assertEqual(ch.tvg_id,'一台');self.assertEqual(ch.tvg_name,'一台')
        event=CatalogChange.objects.get(kind='added')
        _,token=preview([event.pk],'add_channels',self.user)
        apply(token,self.user)
        self.assertTrue(Channel.objects.filter(name='新增二台',channel_id='<cctv:two>').exists())

    def test_mixed_actions_and_foreign_user_tokens_are_rejected(self):
        from web.catalog_changes import preview,apply
        self.refresh([('one','一台')]);event=CatalogChange.objects.get()
        with self.assertRaises(ValidationError):preview([event.pk],'disable_removed',self.user)
        _,token=preview([event.pk],'dismiss',self.user)
        other=get_user_model().objects.create_superuser('other-admin',password='test')
        with self.assertRaises(ValidationError):apply(token,other)

    def test_removed_channel_is_disabled_only_after_confirmation_and_not_if_returned(self):
        from web.catalog_changes import preview,apply
        self.refresh([('one','一台'),('two','二台')]);CatalogChange.objects.all().delete()
        ch=channel('一台','one')
        self.refresh([('two','二台')]);event=CatalogChange.objects.get(kind='removed')
        _,token=preview([event.pk],'disable_removed',self.user)
        ch.refresh_from_db();self.assertEqual(ch.ineed,1)
        self.refresh([('one','一台'),('two','二台')])
        with self.assertRaises(ValidationError):apply(token,self.user)

    def test_refresh_transaction_rolls_back_reports_if_catalog_write_fails(self):
        from django.db import IntegrityError
        with patch('web.models.Channel_list.objects.bulk_create',side_effect=IntegrityError('模拟失败')):
            with self.assertRaises(IntegrityError):self.refresh([('one','一台')])
        self.assertEqual(CatalogChange.objects.count(),0)


class NotificationTests(TestCase):
    def setUp(self):
        self.fetch_policy = patch(
            'web.url_policy.validate_fetch_url',
            side_effect=lambda url, **kwargs: url,
        )
        self.fetch_policy.start()
        self.addCleanup(self.fetch_policy.stop)
        self.config=get_config()
        self.config.options={'notification_enabled':True,'notification_webhook_url':'https://example.invalid/hook?token=secret123',
                             'notification_missing_count':0,'notification_missing_percent':0}
        self.config.save();self.now=timezone.now()

    def test_consecutive_source_failures_reset_on_success(self):
        from web.observability import observe
        for _ in range(3):observe('cctv','epg',False,'连接失败')
        row=SourceHealth.objects.get();self.assertEqual(row.consecutive_failures,3)
        observe('cctv','epg',True,'成功');row.refresh_from_db();self.assertEqual(row.consecutive_failures,0)

    @patch('web.tasks.enqueue')
    def test_open_dedupe_reminder_recovery_and_reopen(self,queue):
        from web.notifications import evaluate
        row=SourceHealth.objects.create(source_id='cctv',kind='epg',success=False,consecutive_failures=3,reason='上游失败')
        evaluate(self.now);evaluate(self.now)
        self.assertEqual(AlertEvent.objects.count(),1)
        opened=AlertEvent.objects.get();opened.status='sent';opened.save()
        evaluate(self.now+datetime.timedelta(hours=7))
        self.assertEqual(AlertEvent.objects.filter(phase='reminder').count(),1)
        row.success=True;row.checked_at=self.now+datetime.timedelta(hours=7);row.save()
        evaluate(self.now+datetime.timedelta(hours=7,minutes=1))
        self.assertEqual(AlertEvent.objects.filter(phase='recovered').count(),1)
        self.assertEqual(AlertEvent.objects.filter(phase='reminder').get().status,'cancelled')
        row.success=False;row.save();evaluate(self.now+datetime.timedelta(hours=7,minutes=2))
        self.assertEqual(AlertEvent.objects.filter(phase='opened').count(),2)

    @patch('web.tasks.enqueue')
    def test_recovery_without_delivered_alert_does_not_send_noise(self,queue):
        from web.notifications import evaluate
        row=SourceHealth.objects.create(source_id='cctv',kind='epg',success=False,consecutive_failures=3)
        evaluate(self.now);row.success=True;row.save();evaluate(self.now)
        self.assertEqual(AlertEvent.objects.get().status,'cancelled')

    def test_webhook_failure_is_redacted_retried_and_uses_stable_event_id(self):
        import requests
        from web.notifications import deliver
        state=AlertState.objects.create(key='test')
        event=AlertEvent.objects.create(state=state,phase='test',message='测试',unique_key='stable-id')
        with patch('requests.post',side_effect=requests.ConnectionError('https://example.invalid/?token=secret123')) as post:
            for _ in range(3):deliver(event);event.refresh_from_db()
        self.assertEqual(event.status,'failed');self.assertEqual(event.attempts,3)
        self.assertNotIn('secret123',event.error)
        self.assertEqual(post.call_args.kwargs['json']['event_id'],'stable-id')
        self.assertFalse(post.call_args.kwargs['allow_redirects'])

    @patch('web.tasks.enqueue')
    def test_missing_programme_count_and_ratio_before_and_after_configured_time(self,queue):
        from web.notifications import evaluate
        channel();self.config.options.update(notification_missing_count=1,notification_missing_after='09:00');self.config.save()
        local=timezone.localtime(self.now).replace(hour=8,minute=0)
        evaluate(local);self.assertFalse(AlertState.objects.filter(key='missing-programmes').exists())
        evaluate(local.replace(hour=10));self.assertTrue(AlertState.objects.get(key='missing-programmes').active)

    @patch('web.tasks.enqueue')
    def test_sparse_programme_rule_notifies_after_check_time_and_recovers(self, queue):
        from web.notifications import evaluate
        self.config.options.update(
            notification_sparse_programme_max=1,
            notification_missing_after='09:00',
            notification_missing_count=0,
            notification_missing_percent=0,
        )
        self.config.save()
        ch = channel('单条频道', 'sparse-one')
        day = timezone.localtime(self.now).date()
        start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day, starttime=start,
            endtime=start + datetime.timedelta(hours=1), title='当前节目',
            descr='', source='cctv',
        )
        local = timezone.localtime(self.now).replace(hour=8, minute=0)
        evaluate(local)
        self.assertFalse(AlertState.objects.filter(key='sparse-programmes').exists())
        evaluate(local.replace(hour=10))
        state = AlertState.objects.get(key='sparse-programmes')
        self.assertTrue(state.active)
        event = AlertEvent.objects.get(state=state, phase='opened')
        self.assertIn('单条频道', event.message)
        self.assertIn('不超过 1 条', event.message)
        event.status = 'sent'
        event.save()
        Epg.objects.create(
            channel_id=str(ch.pk), program_date=day,
            starttime=start + datetime.timedelta(hours=1),
            endtime=start + datetime.timedelta(hours=2), title='第二条节目',
            descr='', source='cctv',
        )
        evaluate(local.replace(hour=10, minute=1))
        state.refresh_from_db()
        self.assertFalse(state.active)
        self.assertTrue(AlertEvent.objects.filter(state=state, phase='recovered').exists())
        self.config.options['notification_sparse_programme_max'] = 0
        self.config.save()
        evaluate(local.replace(hour=10, minute=2))
        self.assertFalse(AlertState.objects.get(key='sparse-programmes').active)

    @patch('web.tasks.enqueue')
    def test_disabled_notifications_cancel_pending_and_backup_failure_is_reported(self,queue):
        from web.notifications import evaluate
        Task.objects.create(kind='backup',status='failed',summary='磁盘不足')
        evaluate(self.now);self.assertEqual(AlertEvent.objects.get().state.key,'backup')
        self.config.options['notification_enabled']=False;self.config.save();evaluate(self.now)
        self.assertEqual(AlertEvent.objects.get().status,'cancelled')

    @patch('web.tasks.enqueue')
    def test_switching_off_a_rule_clears_only_its_pending_events_without_recovery(self, queue):
        from web.notifications import evaluate
        Task.objects.create(kind='backup', status='failed', summary='备份失败')
        SourceHealth.objects.create(source_id='tvmao',kind='epg',success=False,consecutive_failures=3)
        evaluate(self.now)
        self.config.options['notification_backup_failed'] = False
        self.config.save()
        evaluate(self.now)
        self.assertEqual(AlertEvent.objects.get(state__key='backup').status, 'cancelled')
        self.assertFalse(AlertState.objects.get(key='backup').active)
        self.assertEqual(AlertEvent.objects.get(state__key='source:tvmao:epg').status, 'pending')
        self.assertFalse(AlertEvent.objects.filter(phase='recovered').exists())

    def test_late_recovery_is_not_sent_after_the_same_source_fails_again(self):
        from web.notifications import deliver
        state = AlertState.objects.create(key='source:cctv:epg',active=True,cycle=2)
        event = AlertEvent.objects.create(state=state,unique_key='source:cctv:epg:1:recovered:0',
                                          phase='recovered',message='已恢复')
        with patch('requests.post') as post:
            deliver(event)
        event.refresh_from_db()
        self.assertEqual(event.status, 'cancelled')
        post.assert_not_called()

    @patch('web.tasks.enqueue')
    def test_interrupted_send_recovers_without_infinite_attempts(self,queue):
        from web.notifications import evaluate
        state=AlertState.objects.create(key='test')
        event=AlertEvent.objects.create(state=state,unique_key='interrupted',phase='test',message='测试',
            status='sending',attempts=2,next_attempt=self.now-datetime.timedelta(minutes=3))
        evaluate(self.now);event.refresh_from_db();self.assertEqual(event.status,'pending')
        event.status='sending';event.attempts=3;event.next_attempt=self.now-datetime.timedelta(minutes=3);event.save()
        evaluate(self.now);event.refresh_from_db();self.assertEqual(event.status,'failed')

    def test_successful_send_and_redirect_failure_do_not_store_endpoint(self):
        from web.notifications import deliver
        state=AlertState.objects.create(key='test')
        event=AlertEvent.objects.create(state=state,unique_key='ack',phase='test',message='测试')
        response=Mock();response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        response.status_code=302
        with patch('requests.post',return_value=response):deliver(event)
        event.refresh_from_db();self.assertEqual(event.status,'pending');self.assertEqual(event.error,'HTTP 302')
        response.status_code=204
        with patch('requests.post',return_value=response):deliver(event)
        event.refresh_from_db();self.assertEqual(event.status,'sent');self.assertEqual(event.attempts,2)

    def test_rule_recovers_while_webhook_request_is_in_flight(self):
        from web.notifications import deliver
        state=AlertState.objects.create(key='source:cctv:epg',active=True,cycle=1)
        event=AlertEvent.objects.create(state=state,unique_key='source:cctv:epg:1:opened:0',phase='opened',message='失败')
        response=Mock();response.status_code=204;response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        def recover(*args,**kwargs):
            AlertState.objects.filter(pk=state.pk).update(active=False,message='来源已恢复')
            return response
        with patch('requests.post',side_effect=recover):deliver(event)
        self.assertEqual(AlertEvent.objects.filter(phase='recovered').count(),1)

    def test_test_notification_rate_limit_and_disabled_retry_queue(self):
        from web.notifications import queue_test,evaluate
        user=get_user_model().objects.create_superuser('notify-admin',password='test')
        with self.captureOnCommitCallbacks(execute=True):queue_test(user)
        with self.assertRaises(ValidationError):queue_test(user)
        AlertEvent.objects.filter(phase='test').update(next_attempt=self.now)
        self.config.options['notification_enabled']=False;self.config.save()
        with patch('web.tasks.enqueue') as queue:evaluate(self.now+datetime.timedelta(seconds=5));queue.assert_called_once()


@override_settings(STORAGES=STATIC)
class ManagementPageTests(TestCase):
    def test_catalog_scope_and_task_buttons_match_permissions(self):
        from django.contrib.auth.models import Permission
        staff = get_user_model().objects.create_user('catalog-staff', is_staff=True)
        staff.user_permissions.set(Permission.objects.filter(content_type__app_label='web',
            codename__in=['view_channel', 'view_task', 'add_task', 'change_channel_list']))
        self.client.force_login(staff)
        config = get_config()
        config.options = {'catalog_sources': ['tvmao']}
        config.save()
        dashboard = self.client.get('/admin/')
        self.assertContains(dashboard, 'name="all_sources" value="1"')
        self.assertNotContains(dashboard, 'name="kind" value="epg"')
        operations = self.client.get('/admin/operations/')
        self.assertContains(operations, '<option value="catalog">')
        self.assertEqual(operations.context['allowed_tasks'], {'catalog'})
        url = '/admin/operations/start/'
        self.assertEqual(self.client.post(url, {'kind':'xmltv'}).status_code, 403)
        self.assertEqual(self.client.post(url, {'kind':'catalog', 'all_sources':'1'}).status_code, 302)
        self.assertEqual(Task.objects.get().params, {'all_sources':True})
        self.client.post(url, {'kind':'catalog', 'source':'cctv', 'all_sources':'1'})
        self.assertEqual(Task.objects.get(source='cctv').params, {})
        config.refresh_from_db()
        self.assertEqual(config.options['catalog_sources'], ['tvmao'])

    def test_pages_are_available_to_admin_and_forbidden_for_staff_without_permission(self):
        admin=get_user_model().objects.create_superuser('workspace-admin',password='test')
        staff=get_user_model().objects.create_user('limited-staff',is_staff=True)
        for user,status in ((admin,200),(staff,403)):
            self.client.force_login(user)
            for path in ('channel-inspection','changes','catalog-changes','notifications'):
                self.assertEqual(self.client.get('/admin/'+path+'/').status_code,status,path)

    def test_read_only_inspection_staff_cannot_queue_crawl_without_channel_change_permission(self):
        from django.contrib.auth.models import Permission
        staff=get_user_model().objects.create_user('readonly-inspector',is_staff=True)
        staff.user_permissions.add(*Permission.objects.filter(content_type__app_label='web',
            codename__in=['view_inspectionreport','view_channel','view_epg','add_task']))
        ch=channel()
        report=InspectionReport.objects.create(user=staff,day=timezone.localdate(),channel_count=1,
            issues=[{'channel_id':ch.pk,'name':ch.name,'kind':'missing','label':'当天无节目','message':'无节目'}])
        self.client.force_login(staff)
        response=self.client.get('/admin/channel-inspection/')
        self.assertEqual(response.status_code,200)
        self.assertNotContains(response,'重抓选中异常频道')
        self.assertEqual(self.client.post('/admin/channel-inspection/',{
            'action':'crawl','report':report.pk,'channel_ids':[ch.pk]}).status_code,403)
        self.assertEqual(Task.objects.count(),0)

    def test_new_management_posts_require_csrf(self):
        from django.test import Client
        user=get_user_model().objects.create_superuser('csrf-workspace-admin',password='test')
        client=Client(enforce_csrf_checks=True);client.force_login(user)
        for path in ('channel-inspection','changes/1','catalog-changes','notifications'):
            self.assertEqual(client.post('/admin/'+path+'/',{}).status_code,403)

    def test_operations_does_not_duplicate_runtime_settings_form(self):
        user = get_user_model().objects.create_superuser(
            'operations-settings-admin', password='test',
        )
        config = get_config()
        config.auto_crawl = True
        config.save()
        self.client.force_login(user)
        settings = self.client.get('/admin/settings/')
        self.assertEqual(settings.status_code, 200)
        settings_html = settings.content.decode()
        from django import forms
        toggle_names = [
            name for name, field in settings.context['settings_form'].fields.items()
            if isinstance(field, forms.BooleanField)
        ]
        self.assertIn('auto_crawl', toggle_names)
        for name in toggle_names:
            self.assertEqual(
                settings_html.count(f'name="{name}"'),
                1,
                name,
            )
        page = self.client.get('/admin/operations/')
        self.assertEqual(page.status_code, 200)
        for name in toggle_names:
            self.assertNotContains(page, f'name="{name}"')
        self.assertNotContains(page, 'name="task_timeout_seconds"')
        self.assertEqual(
            self.client.post('/admin/operations/', {'auto_crawl': ''}).status_code,
            405,
        )
        config.refresh_from_db()
        self.assertTrue(config.auto_crawl)
