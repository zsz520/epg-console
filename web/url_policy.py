"""Network policy for administrator-configurable outbound fetches."""
import ipaddress
import os
import socket
from urllib.parse import urlsplit


class UnsafeURL(ValueError):
    """The target is not safe for a server-side fetch."""


def _allowlist():
    hosts = set()
    networks = []
    for raw in os.getenv('EPG_ALLOW_PRIVATE_FETCH_HOSTS', '').split(','):
        value = raw.strip()
        if not value:
            continue
        try:
            networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            hosts.add(value.rstrip('.').casefold())
    return hosts, networks


def _public_address(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def validate_fetch_url(url, *, https_only=False, resolver=socket.getaddrinfo):
    """Validate a URL before a server-side request, including redirect targets."""
    text = (url or '').strip()
    if not text or len(text) > 4096 or any(
        ord(char) < 32 or ord(char) == 127 for char in text
    ):
        raise UnsafeURL('远程地址格式无效。')
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise UnsafeURL('远程地址格式无效。') from None
    schemes = ('https',) if https_only else ('http', 'https')
    if (
        parts.scheme not in schemes
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
    ):
        if https_only:
            raise UnsafeURL('远程地址必须使用不含账号密码或片段的 HTTPS。')
        raise UnsafeURL('远程地址必须是不含账号密码或片段的 HTTP(S) 地址。')
    host = parts.hostname.rstrip('.').casefold()
    hosts, networks = _allowlist()
    if host in hosts:
        return text
    try:
        addresses = {
            info[4][0].split('%', 1)[0]
            for info in resolver(
                host,
                port or (443 if parts.scheme == 'https' else 80),
                type=socket.SOCK_STREAM,
            )
            if info and len(info) > 4 and info[4]
        }
    except (OSError, ValueError):
        raise UnsafeURL('远程域名无法解析。') from None
    if not addresses:
        raise UnsafeURL('远程域名没有可用地址。')
    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            raise UnsafeURL('远程域名解析到无效地址。') from None
        if any(ip in network for network in networks):
            continue
        if not _public_address(ip):
            raise UnsafeURL('地址指向本机、内网或保留网络，已拒绝访问。')
    return text
