"""What each pipeline stage would pick up if it ran right now.

One definition per stage, imported by BOTH the stage that consumes the rows and
the admin page that counts them. The page used to state what a stage *takes*
("new source items") and leave the only question that matters - is anything
waiting? - to be answered by pressing the button and reading the result line.

Written down once rather than twice on purpose. A count that merely resembled the
stage's own query would agree with it until the first time someone edited one of
them, and a number that is wrong in a way nothing can detect is worse than no
number: it is the same button press, taken on a false premise.

`narrate` is deliberately absent. Its pending set is every published article post
whose rendered script hash differs from the audio already stored for the chosen
voice, which means building the script for every post - not a count, a pass. It
is the one stage whose "due" is not a predicate over indexed columns.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import Select, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import CHECK_KEPT, POST_KINDS, Post, SourceItem, Story
from ..recommend import blocks
from ..recommend.profile import ProfileState


def embed_pending() -> Select:
    return select(SourceItem).where(SourceItem.embedding.is_(None))


def cluster_pending() -> Select:
    return select(SourceItem).where(
        SourceItem.embedding.is_not(None), SourceItem.story_id.is_(None)
    )


def triage_pending() -> Select:
    return select(Story).where(Story.status == "new", Story.item_count > 0)


#: The verdicts that keep a story in the editorial pipeline. A filed story never
#: has one: a correspondent's post arrives finished (0046).
_KEPT_BY_TRIAGE = ("write", "aggregate")


def _not_blocked(profile: ProfileState) -> list:
    """The block as a pipeline filter. A reader-requested story is exempt."""
    block_filters = blocks.filters(profile, Story.id)
    return [or_(Story.origin == "user", and_(*block_filters))] if block_filters else []


def categorize_pending() -> Select:
    """Stories in the feed with no category: the ones triaged before categories
    existed (0066). Triage files every story it judges, so this empties once."""
    return select(Story).where(
        Story.category.is_(None),
        Story.triage_decision.in_(_KEPT_BY_TRIAGE),
        exists(select(Post.id).where(Post.story_id == Story.id, Post.status == "published")),
    )


def check_pending(profile: ProfileState) -> Select:
    """Stories triage kept that the fact check has not judged, or judged before
    their cluster grew past `checked_at` (0066).

    Only inside the clustering window: an older story takes no new items, and
    the night is better spent on news that is still current. Blocked stories wait,
    as they do for the writer, so a block never costs main-model time."""
    since = datetime.now(UTC) - timedelta(days=settings.cluster_window_days)
    return select(Story).where(
        Story.triage_decision.in_(_KEPT_BY_TRIAGE),
        Story.status.in_(("triaged", "aggregated", "written")),
        Story.last_item_at >= since,
        or_(Story.checked_at.is_(None), Story.checked_at < Story.last_item_at),
        *_not_blocked(profile),
    )


def write_pending(profile: ProfileState) -> Select:
    """Blocked stories are excluded rather than demoted: the block is a display
    decision and must not destroy pipeline state, so it takes the profile.

    A reader-requested story is exempt from the block. A block says "stop putting
    this in front of me"; naming a URL says "put this in front of me", and the
    later, more specific instruction wins. Without the exemption a request could
    be swallowed with no error anywhere, which is the failure mode blocks are
    most prone to (see blocks.escape_like).

    Only a story the fact check kept (0066): an article costs minutes of the main
    model, and writing one about a claim the check will drop is the most
    expensive way to show the reader nothing. A reader-requested story does not
    wait for the check, for the reason it is exempt from a block."""
    return select(Story).where(
        Story.status == "triaged",
        Story.triage_decision == "write",
        or_(Story.origin == "user", Story.check_verdict.in_(CHECK_KEPT)),
        *_not_blocked(profile),
    )


def _kinds(attr: str) -> list[str]:
    """The kinds that opted into one stage, read off `models.POST_KINDS`.

    An allowlist, not an exclusion. `qa_pending` used to say `kind != "aggregate"`,
    which enrolled every future kind in main-model review by default and said so
    nowhere - a filed post would have gone to the main model on the strength of
    nobody having thought about it (0046). Naming the kinds that DO take part puts
    the decision in one table, and the table refuses a kind that has not made it.
    """
    return [name for name, kind in POST_KINDS.items() if getattr(kind, attr)]


def qa_pending() -> Select:
    """Posts whose kind declares `reviewed`, and that have no verdict yet.
    An aggregate is an identity-only card and a filed post arrived finished, so
    neither has anything for the main model to review."""
    return select(Post.id).where(
        Post.quality_score.is_(None),
        Post.status == "published",
        Post.kind.in_(_kinds("reviewed")),
    )


def summarize_pending() -> Select:
    """Posts whose kind declares `summarized`, whose card summary is missing or
    stale (0050).

    Staleness is mechanical, which is the whole point: a cluster that grows moves
    `stories.last_item_at` past the summary that described it and so invalidates
    its own card, with no code anywhere remembering to do it. The one thing that
    is not visible from a column is a QA body edit, so `qa` clears
    `summarized_at` - it never clears `summary`, because a published post is
    never left without a card. The old text stands until a better one exists.
    """
    return (
        select(Post.id)
        .join(Story, Story.id == Post.story_id)
        .where(
            Post.status == "published",
            Post.kind.in_(_kinds("summarized")),
            or_(
                Post.summary.is_(None),
                Post.summarized_at.is_(None),
                Post.summarized_at < Story.last_item_at,
            ),
        )
    )


def score_pending() -> Select:
    """Every published post whose kind declares `scored`, every time: the profile
    is one replayed object, so a single signal can move everything's standing (see
    recommend.scoring)."""
    return select(Post.id).where(
        Post.status == "published",
        Post.kind.in_(_kinds("scored")),
    )


async def count(session: AsyncSession, query: Select) -> int:
    return int(
        (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    )


async def stage_backlog(session: AsyncSession, profile: ProfileState) -> dict[str, dict]:
    """Per stage: how many rows are waiting, and whether pressing the button would
    act on them at all.

    `blocked` is not the same as a zero count and must not be rendered as one.
    `qa` and `narrate` return 0 outright when their feature flag is off unless a
    post id was named, so "9 due" beside a button that will do nothing is exactly
    the false premise this module exists to prevent.
    """
    counts = {
        "embed": await count(session, embed_pending()),
        "cluster": await count(session, cluster_pending()),
        "triage": await count(session, triage_pending()),
        "categorize": await count(session, categorize_pending()),
        "check": await count(session, check_pending(profile)),
        "write": await count(session, write_pending(profile)),
        "qa": await count(session, qa_pending()),
        "summarize": await count(session, summarize_pending()),
        "score": await count(session, score_pending()),
    }
    blocked = {
        "qa": None if settings.qa_enabled else "qa_enabled is off",
        "narrate": None if settings.tts_enabled else "tts_enabled is off",
    }
    return {
        stage: {"due": counts.get(stage), "blocked": blocked.get(stage)}
        for stage in (
            "embed",
            "cluster",
            "triage",
            "categorize",
            "check",
            "write",
            "qa",
            "summarize",
            "narrate",
            "score",
        )
    }
