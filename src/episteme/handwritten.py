"""Articles written outside the pipeline, by an agent working in a session (0067).

Three commands, run in the web container, which mounts ./src and so needs no
rebuild:

    docker compose exec -T web python -m episteme.handwritten story 5318 5336 5623
    docker compose exec -T web python -m episteme.handwritten show 2611
    docker compose exec -T web python -m episteme.handwritten file < draft.json

`story` embeds and clusters the named items with the pipeline's own code, so an
item the paused pipeline never reached gets the story it would have got. `show`
prints what the writer is handed for a story. `file` validates a draft and
stores it through `pipeline.publish_article`, the writer's own storage step.

What this module checks is everything the writer's path checks in code: the
section union, the mandatory quiz, the media closed set, the sources built from
the story's items, and further reading only from pages that fetch. What it
cannot check is whether the agent read what it cites, or wrote in the story's
language. The procedure for those is `.claude/skills/write-article/SKILL.md`.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime

from pydantic import Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from . import categories
from .db import SessionLocal
from .llm import gateway
from .llm.observe import llm_context
from .llm.schemas import CardSummary, PostDraft
from .models import PRIMARY_ITEM_ORDER, SourceItem, Story
from .recommend import profile, topics
from .research import ResearchError, fetch_page
from .worker import pipeline


class HandwrittenArticle(PostDraft):
    """A writer's draft plus what the pipeline's other stages would have decided.

    `further_reading_urls` keeps its meaning from `PostDraft`, but nothing here
    holds a fetch log, so `file` fetches every one itself and refuses the draft if
    one does not return text. That proves the page exists and says what its title
    says, not that the agent read it."""

    story_id: int
    #: Who wrote it, stored as `posts.model_used`: the model id, never "claude".
    model: str = Field(min_length=3)
    category: str
    #: Why this story gets an article, stored where triage keeps its reason.
    reason: str = Field(min_length=10)
    #: What was read and which sources were strongest, as the writer's
    #: `finish_research` note is stored.
    notes: str = Field(min_length=10)
    #: The feed card, held to the rules of `ARTICLE_SUMMARY_SYSTEM`.
    summary: str

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: str) -> str:
        if value not in categories.LEAVES:
            raise ValueError(f"{value!r} is not a category; one of {categories.LEAVES}")
        return value

    @field_validator("summary")
    @classmethod
    def _card(cls, value: str) -> str:
        return CardSummary(summary=value).summary.strip()


async def _items(session, ids: list[int]) -> list[SourceItem]:
    rows = (
        (
            await session.execute(
                select(SourceItem)
                .options(joinedload(SourceItem.source))
                .where(SourceItem.id.in_(ids))
                .order_by(*PRIMARY_ITEM_ORDER)
            )
        )
        .scalars()
        .all()
    )
    missing = set(ids) - {item.id for item in rows}
    if missing:
        raise SystemExit(f"no such items: {sorted(missing)}")
    return list(rows)


async def story(item_ids: list[int]) -> None:
    """Embed and cluster these items as the pipeline would, then list the stories
    they are in. Items already clustered are left where they are."""
    async with SessionLocal() as session:
        items = await _items(session, item_ids)
        unembedded = [item for item in items if item.embedding is None]
        if unembedded:
            with llm_context(stage="embed"):
                vectors = await gateway.embed([pipeline.embed_text(i) for i in unembedded])
            for item, vector in zip(unembedded, vectors, strict=True):
                item.embedding = vector
        for item in items:
            if item.story_id is None:
                await pipeline.cluster_item(session, item)
        await session.commit()
        for story_id in sorted({item.story_id for item in items}):
            row = await session.get(Story, story_id)
            members = await pipeline._story_items(session, row)
            print(
                f"story {story_id}: {row.status}, {row.item_count} items, "
                f"written in {pipeline.story_language(members)}"
            )
            for item in members:
                when = f"{item.published_at:%Y-%m-%d %H:%M}" if item.published_at else "undated"
                print(f"  {item.id} {when} [{item.source.name}] {item.title}")


async def show(story_id: int) -> None:
    """What the writer would be handed for this story, and the choices it needs."""
    async with SessionLocal() as session:
        row = await session.get(Story, story_id)
        if row is None:
            raise SystemExit(f"no story {story_id}")
        items = await pipeline._story_items(session, row)
        state = await profile.load(session)
        reader = profile.describe(state, labels=await topics.slug_labels(session))
        print(f"Story {story_id}: status {row.status}, category {row.category}")
        print(f"Write in: {pipeline.story_language(items)}")
        print(f"Categories: {', '.join(categories.LEAVES)}\n")
        print(
            pipeline._writer_seed(
                pipeline._writer_sources(items), pipeline.media_candidates(items), reader
            )
        )


async def _fetch_log(urls: list[str]) -> list[dict]:
    log: list[dict] = []
    for url in urls:
        try:
            page = await fetch_page(url)
        except ResearchError as exc:
            raise SystemExit(f"further reading {url} does not fetch: {exc}") from exc
        if not page.get("text"):
            raise SystemExit(f"further reading {url} fetched no text")
        log.append({"url": page["url"], "title": page.get("title") or page["url"]})
    return log


async def file(raw: str) -> None:
    try:
        draft = HandwrittenArticle.model_validate_json(raw)
    except ValidationError as exc:
        raise SystemExit(f"draft refused:\n{exc}") from exc
    fetch_log = await _fetch_log(draft.further_reading_urls)
    async with SessionLocal() as session:
        row = await session.get(Story, draft.story_id)
        if row is None:
            raise SystemExit(f"no story {draft.story_id}")
        items = await pipeline._story_items(session, row)
        # Closed set, as for the writer, minus the minting: minting can ask the
        # fast model, and this runs while the pipeline may be paused.
        known = await topics.resolve_entries(session, draft.topics, allow_new=False)
        labels = pipeline._ordered_labels(draft.topics, {r: t.label for r, t in known.items()})
        dropped = [raw for raw in draft.topics if raw not in known]
        if not labels:
            raise SystemExit(f"no topic resolves onto the vocabulary: {draft.topics}")
        further = pipeline._further_reading_section(
            fetch_log, {item.url for item in items}, [entry["url"] for entry in fetch_log]
        )
        post = await pipeline.publish_article(
            session,
            row,
            items,
            draft,
            further=further,
            topics=labels,
            model_used=draft.model,
        )
        post.summary = draft.summary
        post.summarized_at = datetime.now(UTC)
        row.triage_decision = "write"
        row.triage_reason = draft.reason
        row.category = draft.category
        row.research_notes = {"fetched": fetch_log, "notes": draft.notes}
        await session.commit()
        print(f"post {post.id} published for story {row.id}: {post.title}")
        print(f"topics {labels}" + (f", dropped {dropped}" if dropped else ""))


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m episteme.handwritten")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("story").add_argument("item_ids", type=int, nargs="+")
    commands.add_parser("show").add_argument("story_id", type=int)
    commands.add_parser("file", help="reads the draft JSON from stdin")
    args = parser.parse_args()
    if args.command == "story":
        asyncio.run(story(args.item_ids))
    elif args.command == "show":
        asyncio.run(show(args.story_id))
    else:
        asyncio.run(file(sys.stdin.read()))


if __name__ == "__main__":
    main()
