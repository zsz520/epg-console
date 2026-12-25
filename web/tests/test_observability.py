from django.test import SimpleTestCase

from web.observability import classify


class ObservabilityClassificationTests(SimpleTestCase):
    def test_missing_future_day_is_upstream_availability(self):
        messages = (
            '接口请求成功，但未提供该日期节目。',
            '接口请求成功，但该频道在请求日期暂无节目；保留原节目。',
            '没有 2026-12-26 的节目，保留原节目。',
            '没有请求日期 2026-12-26 的节目，保留原节目。',
            '没有对应日期的节目单，保留原数据。',
            '官方接口没有返回节目，保留原节目。',
        )
        for message in messages:
            self.assertEqual(classify(message), 'upstream', message)

    def test_configuration_and_protocol_errors_remain_distinct(self):
        self.assertEqual(classify('未配置 ZJYD_SESSION，请读取登录会话。'), 'config')
        self.assertEqual(classify('未提供有效 Token，无法访问接口。'), 'config')
        self.assertEqual(classify('同一频道在同一开始时间存在冲突节目。'), 'data')
        self.assertEqual(classify('节目字段格式错误。'), 'data')
