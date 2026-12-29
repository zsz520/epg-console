from django import template

register = template.Library()


@register.filter
def navigation_icon(name):
    return {
        'Channel': 'tv', 'Channel_list': 'layers', 'Epg': 'list',
        'TaskWorkspace': 'play', 'XmltvFeed': 'download',
        'SourceEnvironmentWorkspace': 'code', 'SettingsWorkspace': 'settings',
        'MaintenanceWorkspace': 'folder', 'FileWorkspace': 'folder',
        'LogoWorkspace': 'image',
        'AliasWorkspace': 'code',
        'SourceHealthWorkspace': 'pulse', 'WebAccessWorkspace': 'shield',
        'InspectionWorkspace':'pulse','ChangeWorkspace':'list','CatalogChangesWorkspace':'layers','NotificationsWorkspace':'shield',
        'ApiAccessKey': 'shield', 'CrawlLog': 'list',
    }.get(name, 'grid')
