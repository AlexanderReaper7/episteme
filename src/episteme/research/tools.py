"""Read-only research tools handed to the writer's enrichment agent.

Two capabilities, both read-only — the whole injection posture rests on there being
NO tool that can take a consequential action, so a prompt-injection in fetched content
can at worst waste a fetch or degrade one article:

- `web_search(query)`  -> results from our own trusted SearXNG (not agent-controlled).
- `fetch_page(url)`    -> cleaned article text + the page's outbound links, for an
                          arbitrary agent-provided URL, behind an SSRF guard.

`fetch_page` is the untrusted surface, so it is hardened: `polite_get(public_only=True)`
connects only to globally routable addresses, on every redirect too (see
`ingest/addresses.py`), the page has a size cap, and the text is truncated before
anything reaches the model.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import urlencode, urljoin, urlparse

import httpx
import trafilatura
from lxml import html as lxml_html

from ..config import settings
from ..ingest.http import FetchError, polite_get
from ..ingest.page import page_unread

log = logging.getLogger("episteme.research")

_ALLOWED_SCHEMES = {"http", "https"}
_MAX_RESPONSE_BYTES = 4_000_000
_MAX_LINKS = 40


class ResearchError(Exception):
    """A research tool refused or failed a request (bad URL, blocked host, HTTP error).
    Returned to the model as a tool error, never raised out of the loop."""


def _extract_links(raw_html: str, base_url: str) -> list[dict[str, str]]:
    """Absolute http(s) outbound links with their anchor text, de-duplicated. This is
    how the agent finds a source's "Read more" link (which trafilatura's content
    extraction drops)."""
    try:
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return []
    seen: set[str] = set()
    links: list[dict[str, str]] = []
    for anchor in tree.xpath("//a[@href]"):
        href = urljoin(base_url, anchor.get("href", "").strip())
        parsed = urlparse(href)
        if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.hostname:
            continue
        text = " ".join(anchor.text_content().split())[:120]
        if not text or href in seen:
            continue
        seen.add(href)
        links.append({"url": href, "text": text})
        if len(links) >= _MAX_LINKS:
            break
    return links


async def web_search(query: str) -> list[dict[str, str]]:
    """Query our trusted SearXNG JSON API. Not SSRF-guarded: the endpoint is our own
    configured instance, not an agent-provided URL."""
    params = urlencode({"q": query, "format": "json"})
    url = f"{settings.searxng_url.rstrip('/')}/search?{params}"
    try:
        response = await polite_get(url, extra_headers={"Accept": "application/json"})
        response.raise_for_status()
        data = json.loads(response.text)
    except (FetchError, json.JSONDecodeError, httpx.HTTPError, OSError) as exc:
        raise ResearchError(f"search failed: {exc}") from exc
    results = []
    for r in data.get("results", [])[:8]:
        results.append(
            {
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": (r.get("content") or "")[:300],
            }
        )
    return results


async def fetch_page(url: str) -> dict:
    """Fetch an arbitrary URL and return cleaned article text plus outbound links.
    Text is truncated to `enrich_fetch_char_limit`. `url` in the result is the FINAL
    post-redirect URL — the page the content is actually from, which is what fetch
    logs and citations must record. Transport failures and a refused address surface
    as ResearchError — a tool error handed back to the model, never an exception that
    aborts the whole research loop."""
    if page_unread(url):
        raise ResearchError(
            f"{urlparse(url).hostname} refuses automated readers, so its pages are not requested; "
            "use the text you have or another source"
        )
    try:
        response = await polite_get(url, public_only=True)
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
        raise ResearchError(f"fetch failed: {type(exc).__name__}: {exc}") from exc
    try:
        response.raise_for_status()
    except FetchError as exc:
        raise ResearchError(f"HTTP {exc.status_code} fetching {url}") from exc
    if len(response.content) > _MAX_RESPONSE_BYTES:
        raise ResearchError(f"response too large (> {_MAX_RESPONSE_BYTES} bytes)")
    text = trafilatura.extract(response.text, include_comments=False, favor_recall=True) or ""
    return {
        "url": response.url,
        "title": _page_title(response.text),
        "text": text[: settings.enrich_fetch_char_limit],
        "links": _extract_links(response.text, response.url),
    }


def _page_title(raw_html: str) -> str:
    try:
        tree = lxml_html.fromstring(raw_html)
        titles = tree.xpath("//title/text()")
        return " ".join(titles[0].split())[:200] if titles else ""
    except Exception:
        return ""
