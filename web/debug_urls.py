from django.urls import path

from . import debug_api, management_api


urlpatterns = [
    path('status/', debug_api.status, name='ai-debug-status'),
    path('sources/', debug_api.sources, name='ai-debug-sources'),
    path('sources/<str:source_id>/', debug_api.source_detail, name='ai-debug-source'),
    path('channels/', debug_api.channels, name='ai-debug-channels'),
    path('tasks/', debug_api.tasks, name='ai-debug-tasks'),
    path('tasks/<int:pk>/', debug_api.task_detail, name='ai-debug-task'),
    path('tasks/<int:pk>/log/', debug_api.task_log, name='ai-debug-task-log'),
    path('failures/', debug_api.failures, name='ai-debug-failures'),
    path('config/', debug_api.config, name='ai-debug-config'),
    path('manage/logos/', management_api.batch_logos, name='ai-manage-logos'),
    path('manage/settings/', management_api.update_settings, name='ai-manage-settings'),
]
