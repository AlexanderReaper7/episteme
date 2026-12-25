"""A write that another site's page sent is refused (0070).

Nothing here has a login, so a browser that can open Episteme can also be used by
any page it shows: a form or a `fetch` on another site reached every POST route,
the assistant's approval among them. Browsers say where a request came from, and
this is the one place that reads it.

It judges only what a browser marked. A request with neither header passes, which
is what the Android app, the warden and curl send.
"""

from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_READS = {"GET", "HEAD", "OPTIONS"}


def from_another_site(headers: Headers) -> bool:
    """`Sec-Fetch-Site` where the browser sends it, else `Origin` against `Host`.
    `same-site` counts as another site: every other service on the tailnet, and
    every other port of this host, is that to a browser."""
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site not in ("same-origin", "none")
    origin = headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != headers.get("host")


class RefuseCrossSiteWrites:
    """Plain ASGI, not `BaseHTTPMiddleware`, which would sit in the middle of the
    chat and log streams."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in _READS
            and from_another_site(Headers(scope=scope))
        ):
            refusal = PlainTextResponse("Refused: this write came from another site.", 403)
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)
