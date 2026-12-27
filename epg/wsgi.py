"""
WSGI config for epg project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/3.2/howto/deployment/wsgi/
"""

import os
from pathlib import Path

from django.conf import settings
from django.core.wsgi import get_wsgi_application

from web.logo_static import LogoWhiteNoise

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "epg.settings")

application = LogoWhiteNoise(
    get_wsgi_application(),
    Path(settings.DATA_DIR) / 'logo',
)
