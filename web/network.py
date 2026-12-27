"""Network helpers for deployments behind the bundled Nginx front end."""
import ipaddress
import os


def _trusted_proxies():
    values = set()
    for item in os.getenv('EPG_TRUSTED_PROXY', '').split(','):
        if item.strip().casefold() == 'unix':
            values.add('unix')
            continue
        try:
            values.add(str(ipaddress.ip_address(item.strip())))
        except ValueError:
            continue
    return values


def client_ip(request):
    remote = (request.META.get('REMOTE_ADDR') or '').strip()
    trusted = _trusted_proxies()
    if not remote and 'unix' in trusted:
        forwarded = (request.META.get('HTTP_X_REAL_IP') or '').strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return ''
    try:
        normalized = str(ipaddress.ip_address(remote))
    except ValueError:
        return remote
    if normalized not in trusted:
        return normalized
    forwarded = (request.META.get('HTTP_X_REAL_IP') or '').strip()
    try:
        return str(ipaddress.ip_address(forwarded))
    except ValueError:
        return normalized
