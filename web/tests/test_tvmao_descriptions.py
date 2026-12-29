import os
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from crawl import source_env
from crawl.spiders import tvmao
from web.options import DEFAULTS
from web.runtime_config import get_config


class TvmaoDescriptionTests(SimpleTestCase):
    def setUp(self):
        self.rows = [{
            'title': '测试节目',
            'desc': '',
            '_detail_url': 'https://www.tvmao.com/program/detail',
        }]

    def test_description_fetch_is_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('TVMAO_FETCH_DESCRIPTIONS', None)
            with patch.object(tvmao, '_detail_description') as fetch:
                result = tvmao._attach_descriptions(self.rows)
        self.assertEqual(result[0]['desc'], '')
        fetch.assert_not_called()
        self.assertFalse(DEFAULTS['tvmao_fetch_descriptions'])

    def test_description_fetch_runs_only_when_enabled(self):
        with patch.dict(os.environ, {'TVMAO_FETCH_DESCRIPTIONS': '1'}):
            with patch.object(
                tvmao, '_cached_detail_description', return_value='',
            ), patch.object(
                tvmao, '_detail_description', return_value='节目简介',
            ) as fetch:
                result = tvmao._attach_descriptions(self.rows)
        self.assertEqual(result[0]['desc'], '节目简介')
        fetch.assert_called_once()


class SourceEnvironmentOptionTests(TestCase):
    def test_tvmao_environment_reflects_runtime_setting(self):
        config = get_config()
        config.options = {'tvmao_fetch_descriptions': True}
        config.save()
        row = SimpleNamespace(extra_env={}, workers=1, proxies='')
        with patch('crawl.source_env.read', return_value=row), patch.dict(
            os.environ, {}, clear=False,
        ):
            os.environ.pop('TVMAO_FETCH_DESCRIPTIONS', None)
            with source_env.scope('tvmao'):
                self.assertEqual(os.environ['TVMAO_FETCH_DESCRIPTIONS'], '1')
