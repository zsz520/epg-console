from django.urls import path

from . import debug_api, management_api


urlpatterns = [
    path('', debug_api.index, name='ai-debug-index'),
    path('version/', debug_api.version, name='ai-debug-version'),
    path('status/', debug_api.status, name='ai-debug-status'),
    path('sources/', debug_api.sources, name='ai-debug-sources'),
    path('sources/<str:source_id>/', debug_api.source_detail, name='ai-debug-source'),
    path('channels/', debug_api.channels, name='ai-debug-channels'),
    path('channels/<int:pk>/', debug_api.channel_detail, name='ai-debug-channel'),
    path('channels/<int:pk>/programmes/', debug_api.channel_programmes, name='ai-debug-channel-programmes'),
    path('xmltv/', debug_api.xmltv, name='ai-debug-xmltv'),
    path('tasks/', debug_api.tasks, name='ai-debug-tasks'),
    path('tasks/<int:pk>/', debug_api.task_detail, name='ai-debug-task'),
    path('tasks/<int:pk>/log/', debug_api.task_log, name='ai-debug-task-log'),
    path('failures/', debug_api.failures, name='ai-debug-failures'),
    path('inspections/', debug_api.inspections, name='ai-debug-inspections'),
    path('inspections/<int:pk>/', debug_api.inspection_detail, name='ai-debug-inspection'),
    path('changes/', debug_api.changes, name='ai-debug-changes'),
    path('changes/<int:pk>/', debug_api.change_detail, name='ai-debug-change'),
    path('catalog-changes/', debug_api.catalog_changes, name='ai-debug-catalog-changes'),
    path('notifications/', debug_api.notifications, name='ai-debug-notifications'),
    path('logs/crawl/', debug_api.crawl_logs, name='ai-debug-crawl-logs'),
    path('logs/access/', debug_api.access_logs, name='ai-debug-access-logs'),
    path('config/', debug_api.config, name='ai-debug-config'),
    path('manage/logos/', management_api.batch_logos, name='ai-manage-logos'),
    path('manage/settings/', management_api.update_settings, name='ai-manage-settings'),
]
