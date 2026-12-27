"""Application URL routes with configurable public and administration prefixes."""

from django.http import HttpResponse
from django.urls import include, path

import web.views
from web.console import console_site
from web.logos import serve as serve_logo
from web.path_config import DEFAULTS
from web.public_channels import detail as channel_detail


def empty_root(request):
    response = HttpResponse(status=404)
    response['Cache-Control'] = 'no-store'
    return response


def build_urlpatterns(prefixes=None):
    values = {**DEFAULTS, **(prefixes or {})}
    web_prefix = values['web_prefix']
    epg_prefix = values['epg_prefix']
    admin_prefix = values['admin_prefix']
    return [
        path("", empty_root, name='empty-root'),
        path("logo/<str:name>", serve_logo, name='local-logo'),
        path(f"{web_prefix}/", web.views.index, name='public-index'),
        path(f"{web_prefix}/channel/<int:pk>/", channel_detail, name='public-channel'),
        path(f"{web_prefix}/channel/<str:name>/", channel_detail, name='public-channel-name'),
        path(f"{web_prefix}/category/<str:category>/", web.views.index, name='public-category'),
        path(f"{epg_prefix}/", web.views.diyp, name='diyp'),
        path(f"{epg_prefix}/<str:title>", web.views.download, name='epg-download'),
        path("api/ai/", include("web.debug_urls")),
        path(f"{admin_prefix}/", console_site.urls),
    ]


urlpatterns = build_urlpatterns()


def configure(prefixes=None):
    global urlpatterns
    urlpatterns = build_urlpatterns(prefixes)
