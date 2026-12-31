"""Public-address checks shared by every page fetch (brain, desk, Think Tank).

The standard library's `is_global` leaves a few special ranges (NAT64/Well-Known-prefix, multicast,
unspecified/reserved) usable for SSRF in some environments; deny those explicitly.
"""
from __future__ import annotations

import ipaddress

_V6_BLOCKED = tuple(ipaddress.ip_network(n) for n in (
    "64:ff9b::/96", "64:ff9b:1::/48", "ff00::/8", "::/128", "::1/128",
    "2001:db8::/32", "100::/64", "2002::/16",
))
_V4_BLOCKED = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16",
    "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "255.255.255.255/32",
))


def is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(value or "").split("%")[0])
    except ValueError:
        return False
    if not ip.is_global:
        return False
    blocked = _V6_BLOCKED if ip.version == 6 else _V4_BLOCKED
    return not any(ip in net for net in blocked)
