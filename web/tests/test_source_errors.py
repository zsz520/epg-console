import datetime
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from crawl.source_utils import normalize_source_error, programme_result


class SourceErrorNormalizationTests(TestCase):
    def test_normalizes_duplicate_names_and_internal_prefixes(self):
        self.assertEqual(
            normalize_source_error('示例来源', 'spider-example- 接口 HTTP 404'),
            '示例来源：接口 HTTP 404',
        )
        self.assertEqual(
            normalize_source_error(
                '陕西移动易视腾',
                '陕西移动易视腾：陕西移动易视腾接口 HTTP 404，保留原数据。',
            ),
            '陕西移动易视腾：接口 HTTP 404，保留原数据。',
        )
        self.assertEqual(
            normalize_source_error('川流TV', '川流 TV：没有节目。'),
            '川流TV：没有节目。',
        )
        self.assertEqual(
            normalize_source_error('来源', 'HTTP 404：接口不存在。'),
            '来源：HTTP 404：接口不存在。',
        )
        self.assertEqual(
            normalize_source_error(
                '来源', '请求 https://example.test/api?token=private 失败。',
            ),
            '来源：请求 [来源接口] 失败。',
        )

    def test_programme_result_adds_one_source_prefix(self):
        @programme_result('示例来源')
        def broken(channel, identifier, day):
            return {
                'success': 0, 'epgs': [], 'ban': 0,
                'msg': '示例来源：示例来源：接口没有返回有效 JSON。',
            }

        result = broken(None, 'id', timezone.localdate())
        self.assertEqual(result['msg'], '示例来源：接口没有返回有效 JSON。')

    def test_epg_func_normalizes_external_source_message(self):
        from crawl import spiders

        def fake(channel, identifier, day):
            return {
                'success': 0, 'epgs': [], 'ban': 0,
                'msg': '外置来源：外置来源接口请求失败，保留原数据。',
            }

        source = SimpleNamespace(
            name='外置来源', channels='get_channels_external',
        )
        with patch(
            'crawl.source_registry.registry',
            return_value=({'external': source}, []),
        ), patch.dict(spiders.epg_funcs, {'external': fake}, clear=False):
            result = spiders.epg_func(
                None, 'id', timezone.localdate(), source='external',
            )
        self.assertEqual(
            result['msg'],
            '外置来源：接口请求失败，保留原数据。',
        )

    def test_template_returns_raw_reason_for_backend_formatting(self):
        root = Path(__file__).resolve().parents[2]
        path = root / 'crawl' / 'spiders' / '_template.py'
        spec = importlib.util.spec_from_file_location('source_template_test', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = module.get_epgs_example(
            None, 'channel', datetime.date(2026, 12, 30),
        )
        self.assertEqual(
            result['msg'],
            '请先填写真实接口地址，并按接口格式修改解析函数。',
        )
        self.assertNotIn('示例来源：', result['msg'])
