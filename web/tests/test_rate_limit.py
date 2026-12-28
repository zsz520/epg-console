from unittest.mock import patch

from django.test import TestCase, override_settings

from web.api_access import quota
from web.models import ApiRateBucket
from web.rate_limit import consume


class FakeCache:
    def __init__(self):
        self.data = {}
        self.ttls = {}
        self.fail = False

    def add(self, key, value, timeout=None):
        if self.fail:
            return None
        if key in self.data:
            return False
        self.data[key] = value
        self.ttls[key] = timeout
        return True

    def incr(self, key, delta=1):
        if self.fail:
            return None
        if key not in self.data:
            raise ValueError('missing')
        self.data[key] += delta
        return self.data[key]


class FakeScript:
    def __init__(self, client):
        self.client = client

    def __call__(self, keys, args):
        key = keys[0]
        self.client.values[key] = self.client.values.get(key, 0) + 1
        return self.client.values[key]


class FakeRedisClient:
    def __init__(self):
        self.values = {}

    def register_script(self, script):
        return FakeScript(self)


class RateLimitTests(TestCase):
    def test_redis_bucket_limits_without_database_rows(self):
        cache = FakeCache()
        now = 125.5
        first = consume('diyp', '203.0.113.10', 2, now=now, cache=cache)
        second = consume('diyp', '203.0.113.10', 2, now=now, cache=cache)
        third = consume('diyp', '203.0.113.10', 2, now=now, cache=cache)
        self.assertEqual(first, (True, 55))
        self.assertEqual(second, (True, 55))
        self.assertEqual(third, (False, 55))
        self.assertEqual(len(cache.data), 1)
        self.assertEqual(list(cache.ttls.values()), [120])
        self.assertFalse(ApiRateBucket.objects.exists())

    def test_redis_failure_falls_back_to_database(self):
        cache = FakeCache()
        cache.fail = True
        now = 185.5
        first = consume('diyp', '203.0.113.20', 1, now=now, cache=cache)
        second = consume('diyp', '203.0.113.20', 1, now=now, cache=cache)
        self.assertTrue(first[0])
        self.assertFalse(second[0])
        self.assertTrue(ApiRateBucket.objects.exists())

    def test_api_access_quota_uses_shared_redis_path(self):
        client = FakeRedisClient()
        with patch('web.rate_limit._redis_client', return_value=client), \
                patch('web.rate_limit.time.time', return_value=125.5):
            first = quota('diyp', '203.0.113.30', 1)
            second = quota('diyp', '203.0.113.30', 1)
        self.assertEqual(first, (True, 55))
        self.assertEqual(second, (False, 55))
        self.assertFalse(ApiRateBucket.objects.exists())

    @override_settings(EPG_REDIS_RATE_LIMIT=False)
    def test_database_fallback_without_redis_configuration(self):
        now = 245.5
        self.assertTrue(consume('debug', 'key:ip', 1, now=now)[0])
        self.assertFalse(consume('debug', 'key:ip', 1, now=now)[0])
