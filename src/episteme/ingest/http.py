"""Polite HTTP for all source traffic.

Every adapter fetches through `polite_get()`: it enforces a single global
throttle across all outbound requests (min-gap clamp over a normal distribution),
so no matter how many sources or items are queued, upstream servers see slow,
human-ish request pacing.

Three transport *modes*, chosen per source (`http_mode` in the Source config):

- ``polite`` (default): an honest httpx client identifying as `user_agent()`.
  Correct and truthful; the right choice for any source that accepts it.
- ``impersonate``: curl_cffi presenting a real browser's TLS/JA3 fingerprint
  (`impersonate_profile`). For publishers whose bot-detector fingerprints the TLS
  handshake and rejects honest clients regardless of User-Agent, even for feeds
  their robots.txt permits (Phys.org is the worked example: every httpx request
  429s, curl_cffi with a Chrome fingerprint gets the feed). It changes only how
  we *look*, never how hard we hit — the throttle, conditional GETs and 429
  cooldowns all still apply. Opt a source in only after checking robots.txt
  permits the path, and never use it to reach anything robots.txt disallows.
- ``browser``: headless Chromium through Playwright, launched for one request and
  closed after it. For a site that answers only a browser that runs its script.
  An HTML page comes back as the DOM after the page has rendered; anything else,
  a feed included, as the response body, since Chromium would otherwise hand back
  its XML viewer. Same throttle, same robots.txt rule.

Escalation (policy, applied in worker.tasks): a source whose feed is blocked is
bumped one step up the ladder and retried once, then the working mode is persisted.
"""

import asyncio
import random
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal
from urllib.parse import urljoin, urlparse

import httpx
from curl_cffi import CurlOpt
from curl_cffi import requests as cffi
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from ..config import settings
from .addresses import public_addresses

HttpMode = Literal["polite", "impersonate", "browser"]
DEFAULT_MODE: HttpMode = "polite"
# Ordered from most honest to most aggressive; escalate_mode walks this forward.
MODE_LADDER: tuple[HttpMode, ...] = ("polite", "impersonate", "browser")

_lock = asyncio.Lock()
_last_request_at: float = 0.0
_host_last_request_at: dict[str, float] = {}


async def polite_wait(host: str | None = None, host_gap_seconds: float = 0.0) -> None:
    """Block until the globally-throttled next request slot. When a host and a
    per-host gap are given, additionally wait until that many seconds have passed
    since the last request to the same host — the lever for sources whose rate
    limiter trips at the global ~3s pacing (per-source `min_request_gap_seconds`).
    The per-host wait sleeps outside the lock so it never stalls other hosts."""
    global _last_request_at
    while True:
        async with _lock:
            gap = max(
                settings.polite_delay_min_seconds,
                random.gauss(
                    settings.polite_delay_mean_seconds, settings.polite_delay_stddev_seconds
                ),
            )
            now = time.monotonic()
            ready = _last_request_at + gap
            if host and host_gap_seconds > 0:
                ready = max(
                    ready, _host_last_request_at.get(host, float("-inf")) + host_gap_seconds
                )
            if ready <= now:
                _last_request_at = now
                if host:
                    _host_last_request_at[host] = now
                return
            wait = ready - now
        await asyncio.sleep(wait)


class FetchError(Exception):
    """Transport-agnostic HTTP error (>= 400), so callers need not know which
    client produced it. Carries what the retry/cooldown logic needs."""

    def __init__(self, status_code: int, headers: httpx.Headers) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.headers = headers


# What a site's bot check calls itself, as the whole of a page's title or heading.
# TechPowerUp's keeps the article's title and answers 200, so only its heading says
# so (seen 2026-12-26); the other is Cloudflare's.
_BOT_CHECK = re.compile(
    r"<(title|h1)\b[^>]*>\s*(?:Automated bot check in progress|Just a moment\.\.\.)\s*</\1>",
    re.IGNORECASE,
)


class BotCheck(FetchError):
    """The site answered with a page that tests for a browser, whatever its status
    said. A 403 to every caller, because it is the same refusal: a feed's source
    escalates and cools down, and an article keeps the text its feed gave."""

    def __init__(self, headers: httpx.Headers) -> None:
        super().__init__(403, headers)
        self.args = ("a bot check instead of the page",)


class FetchResponse:
    """Minimal, transport-agnostic response returned by `polite_get`."""

    def __init__(
        self, status_code: int, content: bytes, text: str, headers: httpx.Headers, url: str = ""
    ) -> None:
        self.status_code = status_code
        self.content = content
        self.text = text
        self.headers = headers  # case-insensitive (httpx.Headers)
        # The URL that answered, after any redirect: what the content is OF.
        self.url = url

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise FetchError(self.status_code, self.headers)
        if _BOT_CHECK.search(self.text):
            raise BotCheck(self.headers)


def normalize_mode(value: str | None) -> HttpMode:
    return value if value in MODE_LADDER else DEFAULT_MODE  # type: ignore[return-value]


def escalate_mode(mode: str | None) -> HttpMode | None:
    """Next stronger mode after `mode`, or None if already at the top."""
    current = normalize_mode(mode)
    i = MODE_LADDER.index(current)
    return MODE_LADDER[i + 1] if i + 1 < len(MODE_LADDER) else None


def user_agent() -> str:
    """`http_user_agent`, with `+mailto:<http_contact>` when a contact is set."""
    if settings.http_contact:
        return f"{settings.http_user_agent} +mailto:{settings.http_contact}"
    return settings.http_user_agent


class TooManyRedirects(OSError):
    """The redirects went on past `_MAX_REDIRECTS`."""


class ResponseTooLarge(OSError):
    """The decoded body passed `http_max_response_bytes` and was dropped. An
    `OSError` because every caller already handles that as a failed fetch."""

    def __init__(self, url: str) -> None:
        super().__init__(f"more than {settings.http_max_response_bytes} bytes from {url}")


_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_MAX_REDIRECTS = 20
_GetOne = Callable[[str], Awaitable[FetchResponse]]


async def polite_get(
    url: str,
    *,
    mode: HttpMode = DEFAULT_MODE,
    extra_headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
    public_only: bool = False,
    host_gap_seconds: float = 0.0,
) -> FetchResponse:
    """Throttled GET in the given transport mode. A positive `host_gap_seconds` adds
    per-host spacing on top of the global throttle (see polite_wait) — adapters pass
    the source's `min_request_gap_seconds` config.

    `public_only` is for a URL found in fetched content or named by a model: every
    request, redirects included, connects to an address `public_addresses` vetted,
    or fails with `AddressRefused`. In ``browser`` mode only the first URL is
    checked, since Chromium resolves names and follows redirects by itself.

    Redirects are followed here rather than by the client, so that check and the
    size cap see every hop; cookies carry over from one hop to the next, and the
    response's `url` is the one that answered.

    Bounded in both directions, because the worker runs one job at a time and a
    reply that never ends would hold it: the whole fetch, redirects included, gets
    `http_total_timeout_seconds` once the throttle has let it through, and a body
    is dropped with `ResponseTooLarge` past `http_max_response_bytes` decoded.
    Whichever transport ran out of time, the caller sees `TimeoutError`."""
    await polite_wait(urlparse(url).hostname, host_gap_seconds)
    try:
        async with asyncio.timeout(settings.http_total_timeout_seconds):
            if mode == "browser":
                if not follow_redirects:
                    raise ValueError("browser mode always follows redirects")
                if public_only:
                    await public_addresses(url)
                return await _browser_get(url, extra_headers)
            opened = _impersonating if mode == "impersonate" else _honest
            async with opened(extra_headers, public_only) as get:
                for _ in range(_MAX_REDIRECTS):
                    response = await get(url)
                    location = response.headers.get("location")
                    if (
                        not follow_redirects
                        or response.status_code not in _REDIRECT_STATUSES
                        or not location
                    ):
                        return response
                    url = urljoin(url, location)
                    await polite_wait()
            raise TooManyRedirects(f"more than {_MAX_REDIRECTS} redirects, last to {url}")
    except (TimeoutError, httpx.TimeoutException, cffi.exceptions.Timeout) as exc:
        raise TimeoutError(f"timed out fetching {url}: {exc or type(exc).__name__}") from exc


class _PublicTransport(httpx.AsyncHTTPTransport):
    """Connects to the vetted address and keeps the hostname for the Host header
    and the certificate check. Below the client, so its cookies still see the name."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        failure: httpx.ConnectError | None = None
        for address in await public_addresses(str(request.url)):
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions={
                    **request.extensions,
                    "sni_hostname": request.url.raw_host.decode("ascii"),
                },
            )
            try:
                return await super().handle_async_request(pinned)
            except httpx.ConnectError as exc:  # the host's next address may answer
                failure = exc
        assert failure is not None  # public_addresses never returns an empty list
        raise failure


@asynccontextmanager
async def _honest(
    extra_headers: dict[str, str] | None, public_only: bool
) -> AsyncIterator[_GetOne]:
    """``polite`` mode: one httpx client for the fetch and its redirects."""
    async with httpx.AsyncClient(
        timeout=settings.http_timeout_seconds,
        headers={"User-Agent": user_agent(), **(extra_headers or {})},
        transport=_PublicTransport() if public_only else None,
    ) as client:

        async def get(url: str) -> FetchResponse:
            async with client.stream("GET", url) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > settings.http_max_response_bytes:
                        raise ResponseTooLarge(url)
                content = bytes(body)
                # What `response.text` does; it refuses to run on a streamed response.
                text = content.decode(response.encoding or "utf-8", errors="replace")
                return FetchResponse(response.status_code, content, text, response.headers, url)

        yield get


@asynccontextmanager
async def _impersonating(
    extra_headers: dict[str, str] | None, public_only: bool
) -> AsyncIterator[_GetOne]:
    """``impersonate`` mode. curl_cffi supplies a full browser header set (UA,
    sec-ch-ua, Accept, ...) matching the impersonated profile; we add only
    conditional-GET headers."""
    # curl_cffi types `impersonate` as a Literal of known profiles; ours comes
    # from config as a plain str, so hand it over as Any.
    profile: Any = settings.impersonate_profile
    cookies = cffi.Cookies()

    async def get(url: str) -> FetchResponse:
        curl_options: dict = {}
        if public_only:
            addresses = await public_addresses(url)
            target = httpx.URL(url)
            port = target.port or (443 if target.scheme == "https" else 80)
            curl_options[CurlOpt.RESOLVE] = [
                f"{target.raw_host.decode('ascii')}:{port}:{','.join(addresses)}"
            ]
        body = bytearray()

        def keep(chunk: bytes) -> int:
            body.extend(chunk)
            too_large = len(body) > settings.http_max_response_bytes
            return CURL_WRITEFUNC_ERROR if too_large else len(chunk)

        def blocking_get() -> cffi.Response:
            with cffi.Session(cookies=cookies, curl_options=curl_options) as session:
                return session.get(
                    url,
                    impersonate=profile,
                    headers=extra_headers or None,
                    timeout=settings.http_timeout_seconds,
                    allow_redirects=False,
                    content_callback=keep,
                )

        # In a thread: curl_cffi's requests API is sync (its async path uses its own
        # loop, which conflicts with the caller's). Cancelling does not stop a
        # thread, but curl's own `timeout` covers the whole transfer, so it ends;
        # the session lives and dies in the thread, never closed under its feet.
        try:
            response = await asyncio.to_thread(blocking_get)
        except cffi.exceptions.RequestException:
            if len(body) > settings.http_max_response_bytes:
                raise ResponseTooLarge(url) from None
            raise
        cookies.update(response.cookies)
        response.content = bytes(body)  # curl_cffi leaves it empty for a callback
        headers = httpx.Headers({k: v for k, v in response.headers.items() if v is not None})
        return FetchResponse(response.status_code, response.content, response.text, headers, url)

    yield get


async def _browser_get(url: str, extra_headers: dict[str, str] | None) -> FetchResponse:
    """One navigation in a fresh headless Chromium (see the module docstring)."""
    # Imported here: the browsers exist in the image only.
    from playwright.async_api import TimeoutError as NavigationTimeout
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            context = await browser.new_context(extra_http_headers=extra_headers or {})
            page = await context.new_page()
            response = await page.goto(
                url, wait_until="networkidle", timeout=settings.http_timeout_seconds * 1000
            )
            if response is None:  # same-document navigation; cannot happen for a fresh page
                raise FetchError(599, httpx.Headers())
            headers = httpx.Headers(await response.all_headers())
            if "html" in headers.get("content-type", ""):
                text = await page.content()
                content = text.encode()
            else:
                content = await response.body()
                text = content.decode(errors="replace")
            if len(content) > settings.http_max_response_bytes:
                raise ResponseTooLarge(url)
            return FetchResponse(response.status, content, text, headers, page.url)
        except NavigationTimeout as exc:
            raise TimeoutError(str(exc)) from exc
        finally:
            await browser.close()


def parse_retry_after(value: str | None) -> int | None:
    """Retry-After header → seconds from now, or None if absent/unparseable."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        delta = parsedate_to_datetime(value) - datetime.now(UTC)
        return max(0, int(delta.total_seconds()))
    except (ValueError, TypeError):
        return None
