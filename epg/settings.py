import os
from pathlib import Path
from .database_config import build_database
from .redis_config import build_settings as build_redis_settings


def _env_flag(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv('EPG_DATA_DIR', '/data'))
os.environ.setdefault('EPG_DOWNLOAD_DIR', str(DATA_DIR / 'download'))
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or (DATA_DIR / 'secret-key').read_text().strip()
DEBUG = False
ALLOWED_HOSTS = [x.strip() for x in os.getenv('DJANGO_ALLOWED_HOSTS', '*').split(',') if x.strip()]
CSRF_TRUSTED_ORIGINS = [x.strip() for x in os.getenv('DJANGO_CSRF_TRUSTED_ORIGINS', '').split(',') if x.strip()]
CSRF_FAILURE_VIEW = 'web.csrf.failure'
INSTALLED_APPS = ['django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles', 'web']
MIDDLEWARE = ['web.path_middleware.PathConfigMiddleware', 'web.observability.WebAccessMiddleware', 'django.middleware.security.SecurityMiddleware', 'whitenoise.middleware.WhiteNoiseMiddleware', 'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware', 'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware', 'web.change_history.ChangeHistoryMiddleware', 'web.api_access.ApiAccessMiddleware', 'django.contrib.messages.middleware.MessageMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware']
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True, 'OPTIONS': {'context_processors': ['django.template.context_processors.request', 'django.contrib.auth.context_processors.auth', 'django.contrib.messages.context_processors.messages', 'web.categories.navigation', 'web.site_context.site_settings']}}]
ROOT_URLCONF = 'epg.docker_urls'
WSGI_APPLICATION = 'epg.wsgi.application'
DATABASES = {'default': build_database(data_dir=DATA_DIR)}
_REDIS = build_redis_settings()
CACHES = _REDIS['CACHES']
EPG_REDIS_ENABLED = _REDIS['EPG_REDIS_ENABLED']
EPG_REDIS_PREFIX = _REDIS['EPG_REDIS_PREFIX']
EPG_REDIS_RATE_LIMIT = _REDIS['EPG_REDIS_RATE_LIMIT']
SESSION_ENGINE = _REDIS['SESSION_ENGINE']
SESSION_CACHE_ALIAS = _REDIS['SESSION_CACHE_ALIAS']
AUTH_PASSWORD_VALIDATORS = [{'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'}, {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'}]
LANGUAGE_CODE = 'zh-hans'
TIME_ZONE = 'Asia/Shanghai'
USE_I18N = True
USE_TZ = True
STATIC_URL = '/static/'
STATIC_ROOT = Path(os.getenv('EPG_STATIC_ROOT') or (BASE_DIR / 'staticfiles'))
STATICFILES_DIRS = [BASE_DIR / 'static']
STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'}, 'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'}}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_SSL_REDIRECT = _env_flag('EPG_HTTPS_ONLY')
SESSION_COOKIE_SECURE = _env_flag('EPG_SECURE_COOKIES', SECURE_SSL_REDIRECT)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
SECURE_HSTS_SECONDS = max(0, int(os.getenv('EPG_HSTS_SECONDS', '0') or 0))
SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_flag('EPG_HSTS_INCLUDE_SUBDOMAINS')
SECURE_HSTS_PRELOAD = _env_flag('EPG_HSTS_PRELOAD')
if _env_flag('EPG_TRUST_PROXY_SSL'):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')


# 500 editable rows, up to 10 selected categories each, and admin management fields.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 15000
