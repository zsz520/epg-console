from django.test import SimpleTestCase, override_settings

from epg.redis_config import build_settings, redis_url, runtime_summary


class RedisConfigTests(SimpleTestCase):
    def test_without_redis_keeps_dummy_cache_and_database_sessions(self):
        settings = build_settings({})
        self.assertEqual(
            settings['CACHES']['default']['BACKEND'],
            'django.core.cache.backends.dummy.DummyCache',
        )
        self.assertFalse(settings['EPG_REDIS_ENABLED'])
        self.assertFalse(settings['EPG_REDIS_RATE_LIMIT'])
        self.assertEqual(
            settings['SESSION_ENGINE'],
            'django.contrib.sessions.backends.db',
        )

    def test_redis_url_configures_django_redis_and_sessions(self):
        env = {
            'EPG_REDIS_URL': 'rediss://user:p%40ss@redis.example.test:6380/2',
            'EPG_REDIS_PREFIX': 'epg-test',
            'EPG_REDIS_CONNECT_TIMEOUT': '3',
            'EPG_REDIS_SOCKET_TIMEOUT': '4',
            'EPG_REDIS_MAX_CONNECTIONS': '64',
        }
        settings = build_settings(env)
        cache = settings['CACHES']['default']
        self.assertEqual(cache['BACKEND'], 'django_redis.cache.RedisCache')
        self.assertEqual(cache['LOCATION'], env['EPG_REDIS_URL'])
        self.assertEqual(cache['KEY_PREFIX'], 'epg-test')
        self.assertEqual(settings['EPG_REDIS_PREFIX'], 'epg-test')
        self.assertTrue(cache['OPTIONS']['IGNORE_EXCEPTIONS'])
        self.assertEqual(cache['OPTIONS']['SOCKET_CONNECT_TIMEOUT'], 3)
        self.assertEqual(cache['OPTIONS']['SOCKET_TIMEOUT'], 4)
        self.assertEqual(
            cache['OPTIONS']['CONNECTION_POOL_KWARGS']['max_connections'],
            64,
        )
        self.assertTrue(settings['EPG_REDIS_ENABLED'])
        self.assertTrue(settings['EPG_REDIS_RATE_LIMIT'])
        self.assertEqual(
            settings['SESSION_ENGINE'],
            'django.contrib.sessions.backends.cache',
        )

    def test_discrete_redis_settings_quote_credentials(self):
        url = redis_url({
            'EPG_REDIS_HOST': 'redis.internal',
            'EPG_REDIS_PORT': '6380',
            'EPG_REDIS_DB': '3',
            'EPG_REDIS_USERNAME': 'epg user',
            'EPG_REDIS_PASSWORD': 'p@ss:word/#',
        })
        self.assertEqual(
            url,
            'redis://epg%20user:p%40ss%3Aword%2F%23@redis.internal:6380/3',
        )
        self.assertEqual(
            redis_url({'REDIS_URL': 'redis://cache:6379/1'}),
            'redis://cache:6379/1',
        )

    def test_redis_features_can_be_disabled_individually(self):
        settings = build_settings({
            'EPG_REDIS_URL': 'redis://redis:6379/0',
            'EPG_REDIS_SESSIONS': '0',
            'EPG_REDIS_RATE_LIMIT': '0',
        })
        self.assertTrue(settings['EPG_REDIS_ENABLED'])
        self.assertEqual(
            settings['SESSION_ENGINE'],
            'django.contrib.sessions.backends.db',
        )
        self.assertFalse(settings['EPG_REDIS_RATE_LIMIT'])

    def test_invalid_redis_url_is_rejected(self):
        for url in ('http://redis:6379/0', 'redis://', 'unix://'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                redis_url({'EPG_REDIS_URL': url})
        with self.assertRaises(ValueError):
            redis_url({'EPG_REDIS_HOST': 'redis://host'})

    def test_runtime_summary_reports_backends_without_credentials(self):
        with override_settings(
            EPG_REDIS_ENABLED=True,
            EPG_REDIS_RATE_LIMIT=True,
            SESSION_ENGINE='django.contrib.sessions.backends.cache',
        ):
            self.assertEqual(runtime_summary(), {
                'enabled': True,
                'cache_backend': 'redis',
                'session_backend': 'redis',
                'rate_limit_backend': 'redis',
            })
