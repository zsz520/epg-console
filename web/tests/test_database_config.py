from django.test import SimpleTestCase

from epg.database_config import build_database


class DatabaseConfigTests(SimpleTestCase):
    def test_sqlite_remains_the_default_without_a_database_url(self):
        config = build_database(
            {'EPG_DATA_DIR': '/data', 'EPG_DATABASE_PATH': '/tmp/test.sqlite3'},
        )
        self.assertEqual(config['ENGINE'], 'django.db.backends.sqlite3')
        self.assertEqual(config['NAME'], '/tmp/test.sqlite3')
        self.assertEqual(config['OPTIONS'], {'timeout': 60})

    def test_postgresql_url_builds_a_persistent_connection(self):
        config = build_database({
            'EPG_DATABASE_URL': (
                'postgresql://epg:p%40ss@db.example.test:5544/epg_prod'
                '?sslmode=require&connect_timeout=9&application_name=console'
            ),
            'EPG_DB_CONN_MAX_AGE': '120',
        })
        self.assertEqual(config['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(config['NAME'], 'epg_prod')
        self.assertEqual(config['USER'], 'epg')
        self.assertEqual(config['PASSWORD'], 'p@ss')
        self.assertEqual(config['HOST'], 'db.example.test')
        self.assertEqual(config['PORT'], '5544')
        self.assertEqual(config['CONN_MAX_AGE'], 120)
        self.assertTrue(config['CONN_HEALTH_CHECKS'])
        self.assertEqual(config['OPTIONS']['connect_timeout'], 9)
        self.assertEqual(config['OPTIONS']['sslmode'], 'require')
        self.assertEqual(config['OPTIONS']['application_name'], 'console')

    def test_discrete_postgresql_settings_keep_special_password_characters(self):
        config = build_database({
            'EPG_DB_HOST': 'postgres',
            'EPG_DB_PORT': '5433',
            'EPG_DB_NAME': 'epg',
            'EPG_DB_USER': 'epg',
            'EPG_DB_PASSWORD': 'p@ss:word/with#symbols',
            'EPG_DB_SSLMODE': 'disable',
        })
        self.assertEqual(config['ENGINE'], 'django.db.backends.postgresql')
        self.assertEqual(config['HOST'], 'postgres')
        self.assertEqual(config['PORT'], '5433')
        self.assertEqual(config['NAME'], 'epg')
        self.assertEqual(config['PASSWORD'], 'p@ss:word/with#symbols')
        self.assertEqual(config['OPTIONS']['sslmode'], 'disable')

    def test_invalid_database_url_is_rejected(self):
        with self.assertRaises(ValueError):
            build_database({'EPG_DATABASE_URL': 'mysql://db/epg'})
        with self.assertRaises(ValueError):
            build_database({'EPG_DATABASE_URL': 'postgresql://db.example.test/'})
        with self.assertRaises(ValueError):
            build_database({'EPG_DB_HOST': 'db.example.test'})
