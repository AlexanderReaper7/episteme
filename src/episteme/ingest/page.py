"""Fetching and extracting one article page, shared by every adapter whose items
link to articles (`rss`, `listing`, and `reddit` for a link post)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import trafilatura
from trafilatura import extract_metadata

from ..config import settings
from ..models import Source
from .base import ExtractedItem
from .http import HttpMode, normalize_mode, polite_get


def source_mode(source: Source) -> HttpMode:
    """The source's HTTP transport mode (see ingest.http)."""
    return normalize_mode(source.config.get("http_mode"))


def source_host_gap(source: Source) -> float:
    """Extra per-host request spacing for touchy rate limiters (0 = global only)."""
    try:
        return float(source.config.get("min_request_gap_seconds", 0))
    except (TypeError, ValueError):
        return 0.0


# Actual video *embeds* only (iframe players), not mere links — a page's sidebar
# and comments are full of YouTube links, but an embed means the article itself
# presents the video. These populate kind="video" media_refs, the closed set the
# writer's video sections draw from.
_VIDEO_EMBED_RE = re.compile(
    r"https?://(?:www\.)?"
    r"(?:youtube(?:-nocookie)?\.com/embed/[\w-]{6,}|player\.vimeo\.com/video/\d+)"
)


def find_video_embeds(html: str, limit: int = 3) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _VIDEO_EMBED_RE.finditer(html):
        url = match.group(0)
        if url in seen:
            continue
        seen.add(url)
        refs.append({"kind": "video", "url": url})
        if len(refs) >= limit:
            break
    return refs


_PUBLISHED_RE = re.compile(
    r'<meta[^>]+property=["\']article:published_time["\'][^>]+content=["\']([^"\']+)'
)


def page_published(html: str) -> datetime | None:
    """`article:published_time`, the one date meta tag that carries a time of day.
    trafilatura's own date is a day, which would order a day's items arbitrarily."""
    match = _PUBLISHED_RE.search(html)
    if match is None:
        return None
    try:
        published = datetime.fromisoformat(match.group(1))
    except ValueError:
        return None
    return published if published.tzinfo else published.replace(tzinfo=UTC)


def page_title(title: str | None, sitename: str | None) -> str | None:
    """The page's title without the trailing site name most sites append to it
    ("... - VideoCardz.com")."""
    if not title or not sitename:
        return title
    for separator in (" - ", " | ", " – ", " — "):
        suffix = separator + sitename
        if title.endswith(suffix):
            return title[: -len(suffix)]
    return title


# The line that opens a site's own boilerplate, by host: everything from it to the
# end of the text is the site talking about itself, never the article. favor_recall
# keeps it, and the page is read inside Episteme (0066). A line, not a selector,
# because the same cut has to apply to text already stored, whose markup is gone.
# SVT, 2026-11-03: 314 of 321 stored svt.se items held its standards blurb, two of
# them SVT Verifierar's own, and in each of the 56 that went on past it what
# followed was one topic box: a title and a list of links to other SVT articles.
_BOILERPLATE_STARTS = {
    "svt.se": ("Så arbetar vi", "Så arbetar vi på SVT Verifierar"),
}


def strip_boilerplate(url: str, text: str | None) -> str | None:
    """`text` cut at the first line that opens its site's boilerplate, a heading
    or a plain line, so matching is on the whole line and never inside a paragraph."""
    if not text:
        return text
    host = (urlsplit(url).hostname or "").lower()
    for site, starts in _BOILERPLATE_STARTS.items():
        if host != site and not host.endswith("." + site):
            continue
        for start in starts:
            match = re.search(rf"^(?:#+ )?{re.escape(start)}$", text, re.MULTILINE)
            if match:
                text = text[: match.start()].rstrip()
    return text


_FENCE = re.compile(r"^\s*```")


def unindent(text: str | None) -> str | None:
    """`text` with each line's leading whitespace removed outside a ``` fence.

    trafilatura's markdown indents nothing of its own: a list item is a flat `- `
    and code is fenced. What it does keep is the page's HTML indentation, a tab
    before TechPowerUp's headline and six before every Phoronix paragraph
    (2026-12-05: 1044 of 1044 and 455 of 479 stored items), and markdown reads a
    line indented by a tab or four spaces as code, so the app showed each one as
    a code block. A whitespace-only line becomes empty, which markdown treats the
    same and the page's tab-only lines no longer survive as content."""
    if not text:
        return text
    lines = []
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            lines.append(line.lstrip())
        else:
            lines.append(line if fenced else line.lstrip())
    return "\n".join(lines)


def page_unread(url: str) -> bool:
    """Whether `url` is on a host whose article pages are never requested
    (`unread_page_hosts`, 0005). An address that does not parse is not: the fetch
    refuses it."""
    try:
        host = (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in settings.unread_page_hosts)


async def extract_page(url: str, source: Source) -> ExtractedItem:
    return await extract_url(
        url, mode=source_mode(source), host_gap_seconds=source_host_gap(source)
    )


async def extract_url(url: str, *, mode: HttpMode, host_gap_seconds: float = 0.0) -> ExtractedItem:
    """`extract_page` for a page that belongs to no source row: one a Reddit post
    links to, fetched in a mode the caller chose rather than the source's (0065).
    `public_only`, because the URL is whatever a feed, a list or a poster wrote."""
    if page_unread(url):
        return ExtractedItem(text=None)
    response = await polite_get(url, mode=mode, public_only=True, host_gap_seconds=host_gap_seconds)
    response.raise_for_status()
    # favor_recall keeps more of the body ("prefer more text even when unsure")
    # so short-but-real articles aren't reduced to a caption. Outbound links
    # (e.g. a "Read more" to a richer source) live outside the main content and
    # are NOT recoverable here — the research agent parses those from raw HTML
    # via research.tools.fetch_page instead.
    # Markdown, because the page is read inside Episteme (0066): an aggregate
    # renders its items' text, and plain text loses every paragraph break and
    # heading. No links and no images: a link would be one more way off the page
    # and a long URL is tokens in every prompt the text reaches, and the page's
    # pictures come in as media refs, where the closed set and `onerror` apply.
    text = trafilatura.extract(
        response.text,
        include_comments=False,
        favor_recall=True,
        output_format="markdown",
        include_formatting=True,
    )
    text = strip_boilerplate(url, unindent(text))
    media_refs = []
    title = None
    try:
        metadata = extract_metadata(response.text)
        if metadata is not None:
            if metadata.image:
                media_refs.append({"kind": "image", "url": metadata.image})
            title = page_title(metadata.title, metadata.sitename)
    except Exception:  # metadata is best-effort; never fail extraction over it
        pass
    media_refs.extend(find_video_embeds(response.text))
    return ExtractedItem(
        text=text,
        media_refs=media_refs,
        title=title,
        published_at=page_published(response.text),
    )
