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

#: A heading that repeats the item's title, which trafilatura's markdown opens
#: with and the page already prints as its own heading.
_LEADING_H1 = re.compile(r"\A#\s+(.+?)\s*(?:\n|\Z)")


def _body(item: SourceItem) -> str:
    text = item_text(item).strip()
    match = _LEADING_H1.match(text)
    if match and item.title and match.group(1).strip() == item.title.strip():
        text = text[match.end() :].lstrip()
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
