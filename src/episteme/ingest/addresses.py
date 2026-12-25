"""Which addresses a link found in fetched content may lead to.

A feed, a listing, a Reddit post and a language model all hand over URLs nobody
checked, and this process sits on a network with services that trust it. So a
fetch of such a URL (`polite_get(..., public_only=True)`) connects only to an
address `public_addresses` returned, on the first request and on every redirect.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

_ALLOWED_SCHEMES = {"http", "https"}


class AddressRefused(OSError):
    """The URL does not lead to a public address. An `OSError` because that is
    what every caller already handles as "this page could not be fetched"."""


async def public_addresses(url: str) -> list[str]:
    """The addresses the URL's host resolves to, all of them globally routable.

    One address that is not refuses the whole host: loopback, private (with CGNAT
    100.64/10, the tailnet's range), link-local (with 169.254.169.254, cloud
    metadata), ULA, reserved and multicast. The caller connects to what this
    returns rather than to the name. Resolving again at connect time would let a
    DNS server answer with a public address here and a private one there."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:  # an unbalanced bracket in the host
        raise AddressRefused(f"not a URL: {exc}") from None
    if parts.scheme not in _ALLOWED_SCHEMES:
        raise AddressRefused(f"scheme not allowed: {parts.scheme or '(none)'}")
    host = parts.hostname
    if not host:
        raise AddressRefused("URL has no host")
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        raise AddressRefused(f"cannot resolve host: {host}") from None
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%")[0]  # strip zone id
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise AddressRefused(f"host is not globally routable (blocked): {host}")
        addresses.append(address)
    if not addresses:
        raise AddressRefused(f"cannot resolve host: {host}")
    return addresses
