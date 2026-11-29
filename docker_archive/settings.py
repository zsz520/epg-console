"""Docker-only settings; epg/settings.py remains byte-for-byte upstream."""
from epg.settings import *  # noqa: F403

DATA_DIR = Path('/data')
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or (DATA_DIR / 'secret-key').read_text().strip()
DEBUG = False
ALLOWED_HOSTS = [v.strip() for v in os.environ.get('DJANGO_ALLOWED_HOSTS', '*').split(',') if v.strip()]
CSRF_TRUSTED_ORIGINS = [v.strip() for v in os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS', '').split(',') if v.strip()]
DATABASES = {'default': {
    'ENGINE': 'django.db.backends.sqlite3',
    'NAME': str(DATA_DIR / 'original.sqlite3'),
    'OPTIONS': {'timeout': 60},
}}
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.dummy.DummyCache'}}
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
ROOT_URLCONF = 'docker_archive.urls'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'docker_archive.storage.ArchiveStaticStorage'},
}
MIGRATION_MODULES = {'web': 'docker_archive.migrations'}
SECURE_CONTENT_TYPE_NOSNIFF = True
