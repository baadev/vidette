"""Links in Telegram messages: only to an address a phone can open.

A message is read on a phone, usually away from home. A link built from the address the
server binds to (`127.0.0.1`, `localhost`) or a home network address (`192.168.x.x`,
`10.x`, `fe80::`, `*.local`) opens nothing there, so it is never sent: without a base URL
a phone can reach (`notifications.telegram.clip_url`, or `server.base_url` when it is
one) a message carries the file itself, or says where to watch it, but no link.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

_LOCAL_SUFFIXES = (".local", ".localhost", ".lan", ".home", ".internal", ".localdomain")


def reachable(url: str | None) -> bool:
    """Whether `url` points somewhere other than this machine or the home network."""
    if not url:
        return False
    try:
        host = (urlsplit(url).hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if not host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host  # a name: a single-label host is a home network name
    return not (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
    )


def public_base(*candidates: str | None) -> str | None:
    """The first of `candidates` a phone can open, without a trailing slash; None when
    none is set or every one is local."""
    for url in candidates:
        if url and reachable(url):
            return url.rstrip("/")
    return None
