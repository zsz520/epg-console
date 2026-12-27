from django.db import connection
from django.http import JsonResponse
from django.urls import path
from . import urls as upstream_urls


def health(request):
    with connection.cursor() as cursor:
        cursor.execute('SELECT 1')
    return JsonResponse({'status': 'ok'})


def build_urlpatterns(prefixes=None):
    return [path('healthz/', health), *upstream_urls.build_urlpatterns(prefixes)]


urlpatterns = build_urlpatterns()


def configure(prefixes=None):
    global urlpatterns
    urlpatterns = build_urlpatterns(prefixes)
