"""robots.txt for hosts nobody checked by hand (0065).

A feed is added after reading its robots.txt by hand (0005), so `rss` and
`listing` never ask. A Reddit post links to whatever host its poster chose, so
for those pages the check is code: `allowed(url)` reads the host's robots.txt
through `polite_get`, applies the group for our own User-Agent token, which is
the `*` group unless a site names us (the ruling on Ekot in 0063), and caches
the answer for `robots_cache_hours`.

The status codes follow RFC 9309: a 4xx means the host has no rules, so
everything is allowed; a 5xx or a failed connection means the rules could not be
read, so nothing is.
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit

from protego import Protego

from ..config import settings
from .http import polite_get

log = logging.getLogger("episteme.ingest.robots")

# origin -> (monotonic expiry, verdict). The verdict is the parsed rules, or a
# bool when the status code alone decided it.
_cache: dict[str, tuple[float, Protego | bool]] = {}


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


async def _read(origin: str) -> Protego | bool:
    try:
        response = await polite_get(f"{origin}/robots.txt", public_only=True)
    except Exception as exc:
        log.info("robots.txt unreachable for %s (%s); treating it as disallowing", origin, exc)
        return False
    if 400 <= response.status_code < 500:
        return True
    if response.status_code >= 300:
        return False
    return Protego.parse(response.text)


async def allowed(url: str) -> bool:
    origin = _origin(url)
    cached = _cache.get(origin)
    if cached is None or cached[0] <= time.monotonic():
        cached = (time.monotonic() + settings.robots_cache_hours * 3600, await _read(origin))
        _cache[origin] = cached
    verdict = cached[1]
    if isinstance(verdict, bool):
        return verdict
    return verdict.can_fetch(url, settings.http_user_agent)
