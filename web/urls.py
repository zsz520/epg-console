from django.urls import include, path
from . import views

urlpatterns = [
    path("web/", views.web_single_channel_epg),
    path("ai/", include("web.debug_urls")),
]
