import datetime
import json
import os
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.utils import timezone

from web.access_log_buffer import enqueue, flush_now
from web.models import PublicAccessStat, WebAccessLog


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.operations = []

    def rpush(self, key, value):
        self.operations.append(('rpush', key, value))

    def ltrim(self, key, start, end):
        self.operations.append(('ltrim', key, start, end))

    def execute(self):
        if self.redis.fail_pipeline:
            raise RuntimeError('redis unavailable')
        for operation in self.operations:
            if operation[0] == 'rpush':
                self.redis.lists.setdefault(operation[1], []).append(operation[2])
            else:
                self.redis.ltrim(*operation[1:])


class FakeLock:
    def __init__(self, redis):
        self.redis = redis
        self.held = False

    def acquire(self, blocking=False):
        if self.redis.fail_lock:
            raise RuntimeError('redis unavailable')
        if self.redis.locked:
            return False
        self.redis.locked = True
        self.held = True
        return True

    def release(self):
        if self.held:
            self.redis.locked = False


class FakeRedis:
    def __init__(self):
        self.lists = {}
        self.locked = False
        self.fail_pipeline = False
        self.fail_lock = False

    def pipeline(self, transaction=False):
        return FakePipeline(self)

    def lock(self, key, timeout=None, blocking=None):
        return FakeLock(self)

    def lrange(self, key, start, end):
        items = self.lists.get(key, [])
        return list(items[start:] if end == -1 else items[start:end + 1])

    def ltrim(self, key, start, end):
        items = self.lists.get(key, [])
        self.lists[key] = list(items[start:] if end == -1 else items[start:end + 1])


def entry(path, **extra):
    return {
        'created_at': '2026-12-28T10:00:00+00:00',
        'method': 'GET',
        'path': path,
        'status': 200,
        'duration_ms': 12,
        'ip': '203.0.113.10',
        'username': '',
        'user_agent': 'test-agent',
        **extra,
    }


class AccessLogBufferTests(TestCase):
    def test_enqueue_trims_to_max_rows(self):
        redis = FakeRedis()
        with patch('web.access_log_buffer._client', return_value=redis), \
                patch('web.access_log_buffer.maybe_flush', return_value=0):
            for index in range(3):
                self.assertTrue(enqueue(entry(f'/p{index}'), 2))
        key = 'epg-console:access-log:queue'
        values = [json.loads(item) for item in redis.lists[key]]
        self.assertEqual([item['path'] for item in values], ['/p1', '/p2'])

    def test_flush_now_writes_rows_and_clears_queue(self):
        redis = FakeRedis()
        key = 'epg-console:access-log:queue'
        redis.lists[key] = [
            json.dumps(entry('/one')),
            json.dumps(entry('/two', status=404, duration_ms=25)),
        ]
        with patch('web.access_log_buffer._client', return_value=redis):
            self.assertEqual(flush_now(), 2)
        rows = list(WebAccessLog.objects.order_by('path').values(
            'path', 'status', 'duration_ms', 'ip', 'user_agent',
        ))
        self.assertEqual(rows, [
            {
                'path': '/one',
                'status': 200,
                'duration_ms': 12,
                'ip': '203.0.113.10',
                'user_agent': 'test-agent',
            },
            {
                'path': '/two',
                'status': 404,
                'duration_ms': 25,
                'ip': '203.0.113.10',
                'user_agent': 'test-agent',
            },
        ])
        self.assertEqual(redis.lists[key], [])

    def test_enqueue_returns_false_when_redis_fails(self):
        redis = FakeRedis()
        redis.fail_pipeline = True
        with patch('web.access_log_buffer._client', return_value=redis):
            self.assertFalse(enqueue(entry('/fail'), 100))

    def test_background_mode_skips_synchronous_flush(self):
        redis = FakeRedis()
        with patch('web.access_log_buffer._client', return_value=redis), \
                patch('web.access_log_buffer.maybe_flush') as flush, \
                patch.dict(os.environ, {'EPG_ACCESS_LOG_BACKGROUND': '1'}):
            self.assertTrue(enqueue(entry('/background'), 100))
        flush.assert_not_called()

    def test_middleware_queues_access_log_in_redis(self):
        redis = FakeRedis()
        with patch('web.access_log_buffer._client', return_value=redis), \
                patch('web.access_log_buffer.maybe_flush', return_value=0):
            response = Client().get('/api/ai/')
        self.assertEqual(response.status_code, 401)
        self.assertFalse(WebAccessLog.objects.exists())
        key = 'epg-console:access-log:queue'
        self.assertEqual(len(redis.lists[key]), 1)

    def test_flush_aggregates_public_access_without_query_text(self):
        redis = FakeRedis()
        key = 'epg-console:access-log:queue'
        public = {
            'endpoint': 'diyp',
            'channel_id': 7,
            'request_date': '2026-12-29',
            'hit': True,
        }
        redis.lists[key] = [
            json.dumps(entry('/epg/', duration_ms=10, public_access=public)),
            json.dumps(entry('/epg/', duration_ms=30, public_access=public)),
            json.dumps(entry(
                '/epg/',
                status=404,
                duration_ms=5,
                public_access={**public, 'hit': False},
                ch='绝对不能保存的频道名',
            )),
        ]
        with patch('web.access_log_buffer._client', return_value=redis):
            self.assertEqual(flush_now(), 3)

        rows = list(PublicAccessStat.objects.order_by('hit').values(
            'endpoint', 'channel_id', 'request_date', 'hit', 'status',
            'request_count', 'duration_total_ms', 'duration_max_ms',
        ))
        self.assertEqual(rows, [
            {
                'endpoint': 'diyp',
                'channel_id': 7,
                'request_date': datetime.date(2026, 12, 29),
                'hit': False,
                'status': 404,
                'request_count': 1,
                'duration_total_ms': 5,
                'duration_max_ms': 5,
            },
            {
                'endpoint': 'diyp',
                'channel_id': 7,
                'request_date': datetime.date(2026, 12, 29),
                'hit': True,
                'status': 200,
                'request_count': 2,
                'duration_total_ms': 40,
                'duration_max_ms': 30,
            },
        ])
        stored = str(list(PublicAccessStat.objects.values()))
        self.assertNotIn('绝对不能保存的频道名', stored)
        self.assertNotIn('绝对不能保存的频道名', str(list(
            WebAccessLog.objects.values('path', 'user_agent')
        )))

    def test_middleware_queue_contains_only_safe_public_metadata(self):
        redis = FakeRedis()
        secret = '不能进入队列的频道名称'
        with patch('web.access_log_buffer._client', return_value=redis), \
                patch('web.access_log_buffer.maybe_flush', return_value=0):
            response = Client().get('/epg/', {'type': 'icon', 'ch': secret})
        self.assertEqual(response.status_code, 200)
        key = 'epg-console:access-log:queue'
        payload = redis.lists[key][0]
        self.assertNotIn(secret, payload)
        data = json.loads(payload)
        self.assertEqual(data['path'], '/epg/')
        self.assertNotIn('ch', data)
        self.assertEqual(data['public_access'], {
            'endpoint': 'icon',
            'channel_id': 0,
            'request_date': timezone.localdate().isoformat(),
            'hit': False,
        })
