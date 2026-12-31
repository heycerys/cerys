"""Opens a page from the web, and only from the web. A search result or a redirect can point at this computer or at the home network (a router's page,
another program's port), and then its text would end up in a report. So every address is looked up first, refused if it isn't a public one, and the
connection goes to the address that was checked, not to the name again: a name can change its answer in between.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

MAX_REDIRECTS = 5


class NotPublic(ValueError):
    """Safe to show."""


_V6_BLOCKED = tuple(ipaddress.ip_network(n) for n in (
    "64:ff9b::/96", "64:ff9b:1::/48", "ff00::/8", "::/128", "::1/128", "2001:db8::/32", "100::/64", "2002::/16"))
_V4_BLOCKED = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32"))


def _is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(value or "").split("%")[0])
    except ValueError:
        return False
    if not ip.is_global:
        return False
    blocked = _V6_BLOCKED if ip.version == 6 else _V4_BLOCKED
    return not any(ip in net for net in blocked)


def public_address(host: str, port: int) -> str:
    """The address to connect to. Refused if any of the host's addresses is on this computer or in a private network."""
    try:
        found = {info[4][0].split("%")[0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (socket.gaierror, UnicodeError):
        raise NotPublic(f"no address found for {host}") from None
    if not found or not all(_is_public_ip(ip) for ip in found):
        raise NotPublic("that address is on this computer or in a private network")
    return min(found, key=lambda ip: (":" in ip, ip))          # IPv4 first: not every computer has the other


def _target(url: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """(address to ask, headers, extensions) for a page, with the checked address in place of the name."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise NotPublic("only plain http and https addresses can be opened")
    usual = 443 if parts.scheme == "https" else 80
    port = parts.port or usual
    ip = public_address(parts.hostname, port)
    end = "" if port == usual else f":{port}"
    name = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname.encode("idna").decode("ascii")
    address = urlunsplit((parts.scheme, (f"[{ip}]" if ":" in ip else ip) + end, parts.path or "/", parts.query, ""))
    return address, {"Host": name + end}, {"sni_hostname": name} if parts.scheme == "https" and name != ip else {}


@contextmanager
def open_page(client: httpx.Client, url: str) -> Iterator[httpx.Response]:
    """The page's answer, after at most MAX_REDIRECTS redirects, each of them checked like the first address."""
    for _ in range(MAX_REDIRECTS + 1):
        address, headers, extensions = _target(url)
        with client.stream("GET", address, headers=headers, extensions=extensions, follow_redirects=False) as answer:
            if not answer.is_redirect or "location" not in answer.headers:
                yield answer
                return
            url = urljoin(url, answer.headers["location"])
    raise NotPublic("too many redirects")
