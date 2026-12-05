"""What /post/{id} shows, decided once for the web page and /api/posts/{id} (0066).

An article shows its own sections. An aggregate is read inside Episteme: its page
is its story's stored items, primary first, each outlet's text in full and every
original in the sources. The sections are derived here at read time and never
copied into `posts.sections`, because the cluster keeps growing for the rest of
its window and a copy would not.

They are the same section types an article uses, so the web's `_sections.html`
and the app's native reader render an aggregate with nothing new.
"""

from __future__ import annotations

import re
from typing import Any

from ..models import POST_KINDS, Post, SourceItem, item_text

_HEADING = re.compile(r"^#{1,6}\s+")

#: Where a page's own copy of its headline is looked for: among the first
#: `_HEADLINE_WITHIN` non-blank lines, under nothing longer than `_KICKER_CHARS`.
_HEADLINE_WITHIN = 4
_KICKER_CHARS = 40


def _body(item: SourceItem) -> str:
    """The item's text without the page's own copy of its headline, which the page
    already prints as its heading.

    Extraction keeps the headline as a heading or a plain line, and often under a
    short kicker: TechPowerUp's dateline, Ekot's "POLITIK", MIT Technology Review's
    "Sponsored", Nature's "RESEARCH HIGHLIGHT". The kicker stays, because it can
    say something the card does not. A line that repeats the title under a longer
    line is left alone: Archaeology Magazine and ServeTheHome open with a whole
    paragraph and then the title, and that title line is part of their text.
    Measured 2026-12-05 over the 7565 stored items with an extraction: 3516
    headlines go, and 45 that repeat the title under a long line stay."""
    text = item_text(item).strip()
    title = (item.title or "").strip()
    if not title:
        return text
    lines = text.split("\n")
    seen = 0
    for index, line in enumerate(lines):
        bare = line.strip()
        if not bare:
            continue
        if _HEADING.sub("", bare).strip() == title:
            del lines[index]
            # The kicker and the text close up over the blank lines the headline sat between.
            above = "\n".join(lines[:index]).strip()
            below = "\n".join(lines[index:]).strip()
            return f"{above}\n\n{below}".strip() if above else below
        seen += 1
        if seen >= _HEADLINE_WITHIN or len(bare) > _KICKER_CHARS:
            break
    return text


def _media(items: list[SourceItem], kind: str) -> list[dict[str, Any]]:
    """Each distinct media ref of `kind`, stamped with the outlet and article it
    came from, the attribution `pipeline.sanitize_media_sections` stamps."""
    seen: set[str] = set()
    found = []
    for item in items:
        for ref in item.media_refs or []:
            url = ref.get("url")
            if ref.get("kind", "image") != kind or not url or url in seen:
                continue
            seen.add(url)
            found.append(
                {
                    "type": kind,
                    "url": url,
                    "caption": "",
                    "attribution": item.source.name,
                    "source_url": item.url,
                }
            )
    return found


def inline_sections(items: list[SourceItem]) -> list[dict[str, Any]]:
    """An aggregate's page from its items, primary first (`Story.items` order):
    the lead picture, the primary item's text, each other outlet's text under its
    name, any video, then every original as a source."""
    if not items:
        return []
    sections: list[dict[str, Any]] = _media(items, "image")[:1]
    for index, item in enumerate(items):
        text = _body(item)
        if index > 0:
            heading = f"## {item.source.name}"
            if item.title:
                heading += f": {item.title}"
            text = f"{heading}\n\n{text}" if text else heading
        if text:
            sections.append({"type": "prose", "text": text})
    sections.extend(_media(items, "video"))
    sections.append(
        {
            "type": "sources",
            "items": [
                {"title": item.title or item.url, "url": item.url, "outlet": item.source.name}
                for item in items
            ],
        }
    )
    return sections


def title(post: Post, items: list[SourceItem]) -> str | None:
    if POST_KINDS[post.kind].renders == "items":
        return (items[0].title or items[0].url) if items else None
    return post.title


def sections(post: Post, items: list[SourceItem]) -> list[dict[str, Any]]:
    """`items` is `post.story.items`; only a kind that renders its items reads it."""
    if POST_KINDS[post.kind].renders == "items":
        return inline_sections(items)
    return list(post.sections or [])
