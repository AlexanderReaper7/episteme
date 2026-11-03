"""The fact check (0066): one story, the main model, research tools, a verdict.

Runs after triage and before the writer, on every story triage kept, and again
whenever the story's cluster grows past `checked_at`. **A kept verdict is what
puts a story in the feed**: this stage mints its aggregate card, so a story
nothing has checked has no post to show, rather than a post the feed has to
filter out on every read. A dropped verdict (`false`, `rejected`) archives
whatever the story had published.

The evidence is built in code from the pages the run fetched, narrowed to the
ones the verdict cites, the way the writer's further reading is (0007): a URL
the model only names never reaches the page.

A reader-requested story is checked and labelled like any other, but a drop
does not archive it. The request is the later, more specific instruction, the
same reason it is exempt from a block (`pending.write_pending`).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlparse

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .. import rules
from ..config import settings
from ..llm import LLMUnavailable
from ..llm.agent import close, run_tool_loop
from ..llm.harness import Closing, Harness, build, fill
from ..llm.observe import llm_context, llm_conversation
from ..llm.prompts import CHECK_SYSTEM
from ..llm.schemas import CheckResult
from ..llm.tools import Tool, ToolContext, function, register
from ..models import CHECK_KEPT, Post, SourceItem, Story, item_text
from ..recommend import profile
from . import pending
from .control import pause_requested

log = logging.getLogger("episteme.check")


@dataclass
class CheckContext(ToolContext):
    """The check's per-run state, on top of the shared research budgets."""

    nudges: int = 0
    note: str = ""


async def _finish_check(ctx: CheckContext, args: dict) -> str:
    ctx.note = str(args.get("note", "")) or ctx.note
    return "Research closed."


FINISH_CHECK = register(
    Tool(
        name="finish_check",
        schema=function(
            "finish_check",
            "Declare the check's research COMPLETE. Call this once you know enough "
            "to give the verdict, or once it is clear nothing more can be found.",
            {
                "note": {
                    "type": "string",
                    "description": "Short note: what you checked and what you found",
                }
            },
            ["note"],
        ),
        handler=_finish_check,
        context=CheckContext,
        terminal=True,
    )
)

_NUDGE = (
    "Do not describe what you would check - call web_search or fetch_page now, or "
    "call finish_check if the items already settle it."
)
_MAX_NUDGES = 1

_VERDICT_REQUEST = (
    "Now give your verdict on the story. Respond with ONLY the JSON object: the note "
    "first, then the evidence URLs, then the verdict, then the number of the rule a "
    "rejected story breaks (null if it breaks none)."
)


def check_harness(*, language: str, rules_text: str, today: str) -> Harness:
    context = CheckContext(
        max_searches=settings.check_max_searches,
        max_fetches=settings.check_max_fetches,
        # Seen live 2026-11-03: told only to stop, the model searched three more
        # times and fetched none of the pages its results had named.
        search_exhausted=(
            "Search budget exhausted. Fetch the page from your results that would "
            "settle the claim, or call finish_check."
        ),
        fetch_exhausted="Fetch budget exhausted; stop fetching and call finish_check.",
    )

    def on_idle(_text: str) -> str | None:
        # A model that stopped without touching a tool has usually narrated the
        # search it meant to run. One nudge; after that its answer stands.
        if context.nudges < _MAX_NUDGES and context.searches + context.fetches == 0:
            context.nudges += 1
            return _NUDGE
        return None

    return build(
        name="check",
        system=fill(CHECK_SYSTEM, today=today, rules=rules_text, language=language),
        tools=["web_search", "fetch_page", "finish_check"],
        role="main",
        max_steps=settings.check_max_steps,
        wall_clock_seconds=settings.check_wall_clock_seconds,
        context=context,
        on_idle=on_idle,
        closing=Closing(request=_VERDICT_REQUEST, schema=CheckResult, temperature=0.2),
    )


def check_seed(items: list[SourceItem]) -> str:
    """The story as the checker reads it: every item, primary first, with its date,
    because "old news presented as new" is a verdict and needs one."""
    budget = settings.max_check_source_chars
    parts: list[str] = []
    for item in items:
        text = item_text(item)[:budget]
        budget -= len(text)
        when = item.published_at or item.created_at
        dated = f"Published: {when.date().isoformat()}\n" if when else ""
        parts.append(f"[{item.source.name}] {item.title}\nURL: {item.url}\n{dated}{text}")
        if budget <= 0:
            break
    return "The story's items, primary first:\n\n" + "\n\n---\n\n".join(parts)


def evidence(fetch_log: list[dict], cited: list[str], item_urls: set[str]) -> list[dict]:
    """The pages the verdict rests on: fetched in this run AND cited by it.

    The story's own items are left out, since they are already its sources and a
    page cannot corroborate itself."""
    wanted = {url.rstrip("/") for url in cited}
    seen: set[str] = set()
    out: list[dict] = []
    for entry in fetch_log:
        url = entry.get("url", "")
        if not url or url in seen or url in item_urls or url.rstrip("/") not in wanted:
            continue
        seen.add(url)
        out.append(
            {"title": entry.get("title") or url, "url": url, "outlet": urlparse(url).hostname or ""}
        )
    return out


async def _archive_published(session: AsyncSession, story_id: int) -> int:
    result = await session.execute(
        update(Post)
        .where(Post.story_id == story_id, Post.status == "published")
        .values(status="archived", archived_at=datetime.now(UTC))
    )
    return result.rowcount or 0


async def apply_verdict(
    session: AsyncSession,
    story: Story,
    result: CheckResult,
    *,
    fetch_log: list[dict],
    item_urls: set[str],
    rule_ids: set[int],
) -> None:
    """Store one verdict and make the feed agree with it. Does not commit."""
    from .pipeline import ensure_aggregate_post

    story.check_evidence = evidence(fetch_log, result.evidence_urls, item_urls)
    # "corroborated" is a source the check itself found, and the evidence is the
    # pages it found and cited, so a corroboration with none is unconfirmed. Seen
    # live 2026-11-03 with search unreachable: three stories came back corroborated
    # by nothing but their own outlets.
    unsupported = result.verdict == "corroborated" and not story.check_evidence
    story.check_verdict = "unverified" if unsupported else result.verdict
    story.check_note = result.note.strip() or None
    # A rule id the prompt did not list is the model's invention, not a record.
    story.broken_rule_id = (
        result.broken_rule
        if result.verdict == "rejected" and result.broken_rule in rule_ids
        else None
    )
    story.checked_at = datetime.now(UTC)
    if result.verdict in CHECK_KEPT:
        await ensure_aggregate_post(session, story)
    elif story.origin == "user":
        log.info("Check: story %d is %s, kept as the reader asked for it", story.id, result.verdict)
    else:
        archived = await _archive_published(session, story.id)
        log.info(
            "Check dropped story %d (%s), %d post(s) archived", story.id, result.verdict, archived
        )


async def _check_story(
    session: AsyncSession, story: Story, rules_text: str, rule_ids: set[int]
) -> bool:
    from .pipeline import _story_items, story_language

    items = await _story_items(session, story)
    if not items:
        return False
    harness = check_harness(
        language=story_language(items),
        rules_text=rules_text,
        today=datetime.now(UTC).date().isoformat(),
    )
    context: CheckContext = harness.context  # type: ignore[assignment]
    with llm_conversation():  # one provenance chain: research, verdict
        messages: list[dict] = [
            {"role": "system", "content": harness.system},
            {"role": "user", "content": check_seed(items)},
        ]
        await run_tool_loop(harness, messages)
        result = await close(harness, messages, CheckResult)
    if result is None:
        # Unchecked rather than guessed: the story stays out of the feed and is
        # picked up again by the next run, until it leaves the window.
        log.warning("Check verdict failed validation for story %d", story.id)
        return False
    await apply_verdict(
        session,
        story,
        result,
        fetch_log=context.fetch_log,
        item_urls={item.url for item in items},
        rule_ids=rule_ids,
    )
    log.info("Check: story %d %s: %s", story.id, story.check_verdict, result.note)
    return True


async def check_stories(
    session: AsyncSession, limit: int | None = None, story_id: int | None = None
) -> int:
    """Check every story in `pending.check_pending`, reader-requested first and
    then by triage's quality score, until `check_budget_seconds` is spent. An
    explicit `story_id` re-checks that story whatever its state."""
    if story_id is not None:
        query = select(Story.id).where(Story.id == story_id)
    else:
        candidates = pending.check_pending(await profile.load(session)).subquery()
        query = select(candidates.c.id).order_by(
            (candidates.c.origin == "user").desc(),
            candidates.c.rank_score.desc().nulls_last(),
            candidates.c.last_item_at.desc(),
        )
        if limit is not None:
            query = query.limit(limit)
    # Ids, not instances: a failed story's rollback() expires every object in the
    # session, and `session.get` re-loads cleanly after one.
    story_ids = list((await session.execute(query)).scalars())
    if not story_ids:
        return 0
    enabled = await rules.enabled(session)
    rules_text, rule_ids = rules.numbered(enabled), {rule.id for rule in enabled}
    deadline = time.monotonic() + settings.check_budget_seconds
    checked = 0
    for sid in story_ids:
        if time.monotonic() > deadline:
            log.info(
                "check stage hit its budget (%ds) after %d", settings.check_budget_seconds, checked
            )
            break
        if await pause_requested(session):
            log.info("check stage pausing after %d stories", checked)
            break
        story = await session.get(Story, sid)
        if story is None:
            continue
        try:
            with llm_context(stage="check", story_id=sid):
                done = await _check_story(session, story, rules_text, rule_ids)
        except LLMUnavailable:  # not per-story: no story can be checked now
            await session.rollback()
            raise
        except Exception as exc:  # per-story; the next story is still checked
            log.warning("Check failed for story %d: %s", sid, exc)
            await session.rollback()
            continue
        await session.commit()
        checked += done
    return checked
