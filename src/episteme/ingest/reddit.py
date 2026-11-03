"""Reddit, read through the reader's own session (0065).

One source is one subreddit. Config:

- `subreddit`: the name, without `r/`;
- `listing`: `top` (default), `hot`, `new` or `rising`; `t`: `top`'s window, `day`;
- `limit`: posts per listing read, at most 100;
- `min_score`, `exclude_flairs` (a list, case-insensitive), `include_nsfw`;
- `comments`: how many top-level comments to inline, 0 for none.

The stored item is the thread, at its www.reddit.com permalink. Its text is the
self text, or the page a link post points to, then the top comments under a
heading that says whose they are. A linked page keeps 0005: it is fetched only
when its host's robots.txt allows it (`ingest/robots.py`), and never with the
reader's cookie.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from ..config import settings
from ..models import Source
from . import robots
from .base import ExtractedItem, RawItem
from .http import FetchError, HttpMode, polite_get
from .page import extract_url, source_host_gap, source_mode
from .registry import register

log = logging.getLogger("episteme.ingest.reddit")

#: Where an item's URL points, whichever host read it, so the hash does not
#: change with `reddit_base_url`.
WWW = "https://www.reddit.com"
LISTINGS = ("top", "hot", "new", "rising")
_REDDIT_HOSTS = ("reddit.com", "redd.it", "redditmedia.com")
_MEDIA_SUFFIXES = (".jpg", ".jpeg", ".png", ".gif", ".gifv", ".webp", ".mp4")
_POST_ID_RE = re.compile(r"/comments/([a-z0-9]+)")
#: Bodies Reddit leaves in place of a comment or post that is gone.
_GONE = ("[deleted]", "[removed]")


class RedditError(Exception):
    """Reddit answered something that is not a listing. Never a `FetchError`:
    those mean "escalate the transport", and no transport fixes a session."""


class RedditLoginRequired(RedditError):
    """The session is missing or expired. Reddit answers that with a login page,
    which must fail the ingest rather than parse as a subreddit with no posts."""


def _mode(source: Source) -> HttpMode:
    """The source's transport, never a browser: Chromium would send the cookie
    header with every request the page makes, to every host it loads from."""
    mode = source_mode(source)
    return "impersonate" if mode == "browser" else mode


async def _reddit_get(path: str, source: Source) -> Any:
    """GET a path on `reddit_base_url` with the reader's session, as JSON. The
    ONLY function that sends the cookie, and it takes a path rather than a URL so
    it cannot be handed another host. Redirects are not followed, so the cookie
    cannot follow one off Reddit either; a redirect is how an expired session is
    answered."""
    if not settings.reddit_cookie:
        raise RedditLoginRequired("REDDIT_COOKIE is not set")
    if not path.startswith("/"):
        raise ValueError(f"not a path: {path!r}")
    response = await polite_get(
        settings.reddit_base_url.rstrip("/") + path,
        mode=_mode(source),
        extra_headers={"Cookie": settings.reddit_cookie},
        follow_redirects=False,
        host_gap_seconds=source_host_gap(source),
    )
    if 300 <= response.status_code < 400:
        location = response.headers.get("Location", "")
        if "login" in location:
            raise RedditLoginRequired(f"redirected to {location}: the session is expired")
        raise RedditError(f"{path} redirected to {location!r}")
    response.raise_for_status()
    if "json" not in response.headers.get("Content-Type", ""):
        raise RedditLoginRequired(f"{path} answered HTML, not JSON: the session is expired")
    return json.loads(response.text)


def _content(post: dict) -> dict:
    """What a crosspost shows is its parent's; the crosspost keeps the permalink."""
    parents = post.get("crosspost_parent_list") or []
    return parents[0] if parents else post


def _is_reddit(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _REDDIT_HOSTS)


def _youtube_id(url: str) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return parts.path.strip("/") or None
    if host == "youtube.com":
        if parts.path == "/watch":
            return (parse_qs(parts.query).get("v") or [None])[0]
        if parts.path.startswith("/shorts/"):
            return parts.path.removeprefix("/shorts/").strip("/") or None
    return None


def linked_page(post: dict) -> str | None:
    """The page a link post points to, if it is a page an extractor can read: not
    a self post, not Reddit's own image, video or gallery hosting, not a bare
    media file and not a video."""
    content = _content(post)
    if content.get("is_self"):
        return None
    url = content.get("url_overridden_by_dest") or content.get("url")
    if not url or _is_reddit(url) or _youtube_id(url):
        return None
    if urlsplit(url).path.lower().endswith(_MEDIA_SUFFIXES):
        return None
    return url


def post_media(post: dict, limit: int = 10) -> list[dict[str, Any]]:
    """Gallery images in gallery order, else the preview image, plus a YouTube
    embed for a YouTube link. Hotlinked like every other item's media."""
    content = _content(post)
    refs: list[dict[str, Any]] = []
    metadata = content.get("media_metadata") or {}
    for entry in (content.get("gallery_data") or {}).get("items", []):
        meta = metadata.get(entry.get("media_id"), {})
        if meta.get("status") != "valid":
            continue
        url = (meta.get("s") or {}).get("u") or (meta.get("s") or {}).get("gif")
        if url:
            refs.append({"kind": "image", "url": url})
    if not refs:
        for image in (content.get("preview") or {}).get("images", [])[:1]:
            url = (image.get("source") or {}).get("url")
            if url:
                refs.append({"kind": "image", "url": url})
    link = content.get("url_overridden_by_dest") or content.get("url") or ""
    if video := _youtube_id(link):
        refs.append({"kind": "video", "url": f"https://www.youtube.com/embed/{video}"})
    return refs[:limit]


def _keep(post: dict, config: dict, now: datetime) -> bool:
    """The listing's own fields, checked before anything is fetched (0065)."""
    if post.get("stickied") or post.get("promoted") or post.get("removed_by_category"):
        return False
    if post.get("selftext") in _GONE:
        return False
    if post.get("over_18") and not config.get("include_nsfw"):
        return False
    if (post.get("score") or 0) < int(config.get("min_score", 0)):
        return False
    flair = (post.get("link_flair_text") or "").strip().lower()
    if flair and flair in {f.strip().lower() for f in config.get("exclude_flairs", [])}:
        return False
    created = datetime.fromtimestamp(post.get("created_utc", 0), UTC)
    return created >= now - timedelta(days=settings.cluster_window_days)


def parse_listing(data: dict, config: dict, now: datetime) -> list[RawItem]:
    """A listing's posts that pass `_keep`, as items (pure; unit-testable)."""
    items: list[RawItem] = []
    for child in (data.get("data") or {}).get("children", []):
        if child.get("kind") != "t3":
            continue
        post = child.get("data") or {}
        if not post.get("permalink") or not _keep(post, config, now):
            continue
        author = post.get("author")
        items.append(
            RawItem(
                url=WWW + post["permalink"],
                title=post.get("title"),
                author=f"u/{author}" if author and author not in _GONE else None,
                published_at=datetime.fromtimestamp(post["created_utc"], UTC),
                summary=_content(post).get("selftext") or None,
                media_refs=post_media(post),
                links_to=linked_page(post),
            )
        )
    return items


def parse_comments(data: list, limit: int) -> list[dict[str, Any]]:
    """The thread's top-level comments in the order asked for (`sort=top`),
    without moderators' stickies, bots' boilerplate or what was deleted."""
    if len(data) < 2:
        return []
    comments = []
    for child in (data[1].get("data") or {}).get("children", []):
        if child.get("kind") != "t1":
            continue
        comment = child.get("data") or {}
        body = (comment.get("body") or "").strip()
        author = comment.get("author") or ""
        if not body or body in _GONE or author in ("AutoModerator", *_GONE):
            continue
        if comment.get("stickied") or comment.get("distinguished") == "moderator":
            continue
        comments.append({"author": author, "score": comment.get("score") or 0, "body": body})
        if len(comments) >= limit:
            break
    return comments


def compose_text(
    *,
    subreddit: str,
    self_text: str | None,
    page_text: str | None,
    page_url: str | None,
    comments: list[dict[str, Any]],
    score: int | None = None,
    num_comments: int | None = None,
) -> str | None:
    """The item's stored text, as markdown. The comments go under a heading that
    names them as Reddit users' comments, so no stage reads a commenter's claim
    as the post's, or as an outlet's."""
    parts: list[str] = []
    if self_text and self_text.strip() not in _GONE:
        parts.append(self_text.strip())
    if page_text:
        host = urlsplit(page_url or "").hostname or "the linked page"
        parts.append(f"## The linked page, {host}\n\n{page_text.strip()}")
    if comments:
        counts = ", ".join(
            f"{n:,} {label}"
            for n, label in ((score, "points"), (num_comments, "comments"))
            if n is not None
        )
        heading = f"## Top comments from Reddit users on r/{subreddit}"
        if counts:
            heading += f" ({counts})"
        lines = [heading]
        for comment in comments:
            quoted = "\n".join(
                f"> {line}" if line else ">" for line in comment["body"].splitlines()
            )
            lines.append(f"**u/{comment['author']}**, {comment['score']:,} points\n\n{quoted}")
        parts.append("\n\n".join(lines))
    return "\n\n".join(parts) or None


def _subreddit(source: Source) -> str:
    return str(source.config["subreddit"]).strip().removeprefix("r/").strip("/")


async def _linked_text(url: str) -> ExtractedItem | None:
    """The linked page, extracted, or None. Polite first and impersonating where
    the site blocks that (0063); the robots.txt check comes before either."""
    if not await robots.allowed(url):
        log.info("robots.txt disallows %s; keeping the Reddit text alone", url)
        return None
    for mode in ("polite", "impersonate"):
        try:
            return await extract_url(url, mode=mode)
        except FetchError as exc:
            if exc.status_code != 403 or mode == "impersonate":
                log.info("Linked page %s failed: %s", url, exc)
                return None
        except Exception as exc:
            log.info("Linked page %s failed: %s", url, exc)
            return None
    return None


@register
class RedditAdapter:
    type_name = "reddit"

    async def fetch(self, source: Source, since: datetime | None) -> list[RawItem]:
        # `since` is deliberately not applied: `last_fetched_at` would exclude
        # every post made before the last poll, which is exactly the posts whose
        # score has grown past `min_score` since then (0065). The age bound is
        # `_keep`'s cluster window, and the ingest task skips stored hashes.
        config = source.config
        listing = config.get("listing", "top")
        if listing not in LISTINGS:
            raise ValueError(f"listing {listing!r} is not one of {LISTINGS}")
        params: dict[str, Any] = {"limit": min(int(config.get("limit", 25)), 100), "raw_json": 1}
        if listing == "top":
            params["t"] = config.get("t", "day")
        data = await _reddit_get(
            f"/r/{quote(_subreddit(source))}/{listing}.json?{urlencode(params)}", source
        )
        return parse_listing(data, config, datetime.now(UTC))

    async def extract(self, item: RawItem, source: Source) -> ExtractedItem:
        limit = int(source.config.get("comments", 8))
        comments: list[dict[str, Any]] = []
        score = num_comments = None
        match = _POST_ID_RE.search(item.url)
        if limit > 0 and match:
            query = urlencode({"sort": "top", "limit": limit, "depth": 1, "raw_json": 1})
            try:
                data = await _reddit_get(f"/comments/{match.group(1)}.json?{query}", source)
            except FetchError as exc:
                log.info("Comments for %s failed: %s", item.url, exc)
            else:
                if not isinstance(data, list) or not data:
                    raise RedditError(f"comments for {item.url} are not a [post, comments] pair")
                comments = parse_comments(data, limit)
                post = ((data[0].get("data") or {}).get("children") or [{}])[0].get("data", {})
                score, num_comments = post.get("score"), post.get("num_comments")
        page = await _linked_text(item.links_to) if item.links_to else None
        return ExtractedItem(
            text=compose_text(
                subreddit=_subreddit(source),
                self_text=item.summary,
                page_text=page.text if page else None,
                page_url=item.links_to,
                comments=comments,
                score=score,
                num_comments=num_comments,
            ),
            media_refs=page.media_refs if page else [],
        )
