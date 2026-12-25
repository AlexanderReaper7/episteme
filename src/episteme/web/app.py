import hashlib
import json
import math
import mimetypes
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.orm import joinedload, selectinload
from starlette.types import Scope
from starlette_compress import CompressMiddleware

from .. import categories
from ..config import settings
from ..db import SessionLocal
from ..models import POST_KINDS, Correspondent, Post, SourceItem, Story
from ..recommend import blocks, profile
from ..tts import list_voices, pick_default
from ..tts import providers as tts_providers
from ..worker.app import app as job_app
from .admin import _group_calls
from .admin import router as admin_router
from .api import api_post_llm_calls, api_story
from .api import router as api_router
from . import cards, pages
from .bench import router as bench_router
from .chat import router as chat_router
from .correspondents import router as correspondents_router
from .cross_site import RefuseCrossSiteWrites
from .glance import router as glance_router
from .push import router as push_router
from .errors import install_error_handlers
from .feedback import feed_context as feedback_contexts
from .feedback import post_context as feedback_context
from .feedback import router as feedback_router
from .templating import BASE_DIR, _banner_image, fragment_block, render, templates


class RevalidateStaticFiles(StaticFiles):
    """Cache-Control keyed off whether the request carries a `?v=` fingerprint.

    A fingerprinted URL (minted by `templating.asset()`, e.g.
    `/static/vendor/vega.min.js?v=ab12cd34`) is content-addressable: its bytes
    can't change without the version changing, so it's served
    `immutable, max-age=1yr` — the browser reuses it with no revalidation round
    trip at all, and a re-vendored/edited file re-fingerprints to a fresh URL.

    An unversioned request (a direct hit, or a reference we didn't route through
    `asset()`) falls back to `no-cache`: store but revalidate every reuse.
    StaticFiles already sends ETag + Last-Modified and answers conditional GETs
    with a cheap 304, so even that path stays one round-trip from fresh and never
    serves stale CSS/JS after an edit. This rides only on OUR responses;
    externally-hosted (CDN) assets keep caching as their own servers dictate.
    """

    async def get_response(self, path: str, scope: Scope):
        response = await super().get_response(path, scope)
        fingerprinted = "v" in parse_qs(scope.get("query_string", b"").decode("latin-1"))
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if fingerprinted else "no-cache"
        )
        return response


@asynccontextmanager
async def _job_queue(_: FastAPI):
    """The pool every route defers its jobs through, open for as long as the web
    process runs. The worker's is opened by procrastinate's own command.

    Never per request: the app holds one pool, so the first of two overlapping
    requests to finish closed it under the other, which then hung for 30 s and
    failed (2026-12-26: 6 of 10 simultaneous defers).

    Handed over rather than left to `job_app.open_async()`, which waits for a
    connection and would keep the web down while the database is. This pool
    connects in the background and reconnects by itself."""
    async with (
        AsyncConnectionPool(
            settings.database_url,
            open=False,
            min_size=1,
            max_size=4,
            check=AsyncConnectionPool.check_connection,
        ) as pool,
        job_app.open_async(pool),
    ):
        yield


app = FastAPI(title="Episteme", lifespan=_job_queue)
# Negotiates zstd > brotli > gzip > identity per request's Accept-Encoding;
# htmx partials and JSON API responses are the main beneficiaries.
app.add_middleware(CompressMiddleware)
app.add_middleware(RefuseCrossSiteWrites)
# Python's mimetypes table has no entry for .webmanifest, so StaticFiles would
# serve the PWA manifest as application/octet-stream and Chrome would ignore it,
# leaving "install app" greyed out with nothing in the console to say why (0056).
mimetypes.add_type("application/manifest+json", ".webmanifest")
app.mount("/static", RevalidateStaticFiles(directory=BASE_DIR / "static"), name="static")
# Narration MP3s the narrate stage writes into settings.audio_dir (bind-mounted to
# the host in compose). check_dir=False so importing the app never fails when the
# directory is absent (dev/tests); StaticFiles answers Range requests, so <audio>
# seeking works.
app.mount("/media", StaticFiles(directory=settings.audio_dir, check_dir=False), name="media")
app.include_router(api_router)
app.include_router(admin_router)
app.include_router(bench_router)
app.include_router(feedback_router)
app.include_router(chat_router)
# `/c/<slug>/` (0046). Core owns the prefix; the plugins mounted under it are
# whatever `correspondents/__init__` imported.
app.include_router(correspondents_router)
# Glance is core's own page, not a correspondent's, so it sits outside `/c` (0046).
app.include_router(glance_router)
# The Android app's UnifiedPush registrations (0064).
app.include_router(push_router)
# After the routers, so a failure anywhere in them renders the error page rather
# than a bare `Internal Server Error` (0043). `/api` keeps its JSON bodies.
install_error_handlers(app)


def _feed_sort_at(post: Post) -> datetime:
    """Python mirror of the SQL `feed_at` expression, so a rendered row can
    produce the keyset cursor for the next page without re-querying.

    `publish_at` wins where there is one (0046). A correspondent creates a whole
    week of posts from one read, so five of them share a `generated_at` of the day
    they were made; sorting on that would land Friday's card in the feed already
    five days stale."""
    if post.publish_at is not None:
        return post.publish_at
    if post.kind == "aggregate":
        return post.story.last_item_at or post.generated_at
    return post.generated_at


# The instant the freshness term is measured from. Any constant works — it shifts
# every row's rank by the same amount — but a fixed one keeps the numbers small
# and makes a cursor value comparable across requests.
_RANK_EPOCH = datetime(2026, 1, 1, tzinfo=UTC).timestamp()


def _rank_expr(feed_at):
    """The feed's ordering: recency, shifted by how well the post matches the
    interest profile.

        rank = tanh(affinity / scale) + age_in_tau_units

    Read it as "this post ranks as if it were up to `tau` hours newer (or older)
    than it is". `tanh` bounds the shift to ±1 tau unit, which gives the knob a
    meaning a person can hold: at the 36h default, the profile reorders items
    within a day or so and the stream stays legibly chronological; raising tau
    lets affinity reach across more days. `feed_affinity_scale` sets how quickly
    that ceiling is approached.

    The bound is also what keeps the two directions symmetric. An unbounded
    affinity term (e.g. log-sigmoid) gives liking a small ceiling but lets a
    strong dislike bury a post for a week — soft signals are supposed to reorder,
    not to remove; removal is what hard blocks are for.

    Two properties the infinite scroll depends on:

    *Order-preserving over time.* Age enters linearly, so the passage of time
    shifts every row by the same amount and relative order never changes on its
    own. This is the multiplicative-exponential-decay formulation written
    additively, and it is why the expression uses a FIXED epoch rather than
    `now()`: a row's rank is a pure function of the row, so a cursor minted on
    page 1 still means the same thing on page 5. (With `now()` in it, every rank
    would shrink slightly between requests and the last row of each page would
    re-qualify below its own cursor — visible duplicates.)

    *No overflow.* The equivalent multiplicative form, `exp(age / tau)` against a
    fixed epoch, overflows a double within a few years. This one cannot.

    The one thing that CAN reorder rows mid-scroll is new feedback, which
    rewrites `affinity_score`. That is the reader's own deliberate act, and the
    worst case is one card appearing twice.
    """
    affinity = func.coalesce(Post.affinity_score, 0.0)
    shift = func.tanh(affinity / settings.feed_affinity_scale)
    age_term = (func.extract("epoch", feed_at) - _RANK_EPOCH) / (
        settings.feed_freshness_tau_hours * 3600.0
    )
    return shift + age_term


def _rank_value(post: Post) -> float:
    """Python mirror of `_rank_expr`, as the reference definition of the formula
    (`test_scoring` pins the two together) and for callers with no query to hand.

    Deliberately NOT the source of the keyset cursor. `tanh` is a libm function,
    the web container's and Postgres's are separate implementations, and they are
    not required to agree in the last bit. The cursor is compared against
    `_rank_expr` evaluated by Postgres, so a one-ULP disagreement would put the
    boundary row just above its own cursor and serve it twice. `_feed_page` takes
    the value from the query itself, where both sides come from one evaluator."""
    affinity = post.affinity_score or 0.0
    shift = math.tanh(affinity / settings.feed_affinity_scale)
    age_term = (_feed_sort_at(post).timestamp() - _RANK_EPOCH) / (
        settings.feed_freshness_tau_hours * 3600.0
    )
    return shift + age_term


async def _load_story_items(session, posts: list[Post]) -> None:
    """Eager-load items (+ their sources) for the kinds whose cards read them, in
    one batched query keyed by story.

    Which kinds those are is `POST_KINDS[...].needs_items`, not a list of names
    written here: an article card reads the denormalized `Post.banner_url` and
    never touches items, and a kind added later would otherwise render from an
    unloaded relationship and take a query per card to find out. The `Story` rows
    were already loaded by the caller's `selectinload(Post.story)`, so this
    populates `.items` on those same identity-mapped instances (the query result
    itself is unused)."""
    story_ids = [p.story_id for p in posts if POST_KINDS[p.kind].needs_items]
    if not story_ids:
        return
    await session.execute(
        select(Story)
        .options(selectinload(Story.items).joinedload(SourceItem.source))
        .where(Story.id.in_(story_ids))
    )


async def _correspondent_labels(session, posts: list[Post]) -> dict[str, str]:
    """slug -> label for the correspondents behind this page's filed posts.

    A filed card names its correspondent, and the post does not point at one:
    the path is post -> story -> primary item -> source, and `sources.type_name`
    IS the slug (0046). `filing._require_correspondent_source` is what makes that
    hold. One query for the page rather than one per card, and a slug with no row
    simply falls back to the source's own name in the template.
    """
    slugs = {
        item.source.type_name
        for post in posts
        if post.kind == "filed"
        for item in post.story.items[:1]
    }
    if not slugs:
        return {}
    rows = (
        await session.execute(
            select(Correspondent.slug, Correspondent.label).where(Correspondent.slug.in_(slugs))
        )
    ).all()
    return {slug: label for slug, label in rows}


def _visible_now():
    """When a post is in the feed, as clauses (0046, 0050).

    The time bounds are two halves of one policy, written together because they
    are one policy: a post is in the stream between `publish_at` and
    `expires_at`, and NULL means "no bound on that side". No job moves a post
    across either boundary; the clock alone decides, so there is nothing that can
    fail to fire.

    Expiry is FEED-only. The post keeps its own URL, and a correspondent's page
    keeps the week, which is what standing content is for.

    The third clause is what makes "every card carries a summary that stands on
    its own" true rather than aspirational (0050). A summary is written by a
    stage that runs after the post is published, so between `write` and
    `summarize` an article exists with no card text. It waits here instead of
    appearing as a bare headline. This is not a filter compensating for bad data:
    it is where "finished enough to show" is said, next to the other two
    conditions that say the same kind of thing.
    """
    return (
        or_(Post.publish_at.is_(None), Post.publish_at <= func.now()),
        or_(Post.expires_at.is_(None), Post.expires_at > func.now()),
        Post.summary.is_not(None),
    )


def _category_filter(category: str):
    """A leaf is its own stories; a section is its own and every sub-section's
    (0066), the way Google News' section page holds its whole stream."""
    if "/" in category:
        return Story.category == category
    return or_(Story.category == category, Story.category.like(f"{category}/%"))


def _category_nav(category: str | None) -> dict:
    """The section bar above the feed: every section, and under a chosen one its
    sub-sections. Hrefs are built here so the template only lays them out."""
    current = categories.section_of(category) if category else None
    # `active` lights the section the page is in; `current` (aria-current) marks
    # only the link that IS this page, which under a sub-section is the sub's.
    sections = [
        {
            "label": section.label,
            "href": f"/category/{section.slug}",
            "active": section.slug == current,
            "current": section.slug == category,
        }
        for section in categories.SECTIONS
    ]
    subs = []
    section = next((sec for sec in categories.SECTIONS if sec.slug == current), None)
    if section is not None and section.subs:
        subs = [
            {
                "label": f"All {section.label}",
                "href": f"/category/{section.slug}",
                "active": category == section.slug,
                "current": category == section.slug,
            },
            *(
                {
                    "label": label,
                    "href": f"/category/{section.slug}/{slug}",
                    "active": category == f"{section.slug}/{slug}",
                    "current": category == f"{section.slug}/{slug}",
                }
                for slug, label in section.subs
            ),
        ]
    return {"all_active": category is None, "sections": sections, "subs": subs}


async def _feed_page(
    session, cursor: tuple[float, int] | None = None, category: str | None = None
) -> dict:
    """Unified vertical stream (spec §8): one column of every published post —
    generated `article` posts and identity-only `aggregate` cluster cards
    interleaved as equal units, ranked by interest affinity decayed by age
    (`_rank_expr`). Articles age from when they were written; aggregates from
    their story's latest item, so a cluster keeps surfacing as new sources join it.

    Hard blocks are applied as filters BEFORE ranking (`_block_filters`): a
    blocked outlet or keyword is absent, not merely last.

    Paged by keyset, not OFFSET: the stream grows and re-sorts at the head, so an
    offset window would re-serve rows that shifted down between the initial render
    and a `revealed` fetch — visible duplicates. The cursor is the last rendered
    row's `(rank, id)`; we fetch strictly below it. `_rank_expr` is written
    against a fixed epoch precisely so that cursor keeps its meaning: rank is a
    pure function of the row, so nothing drifts across the cursor as time passes.
    Only new feedback can reorder rows mid-scroll, and that is the reader's own
    deliberate act.

    `category` narrows the stream to one section or sub-section (0066), and is
    validated by the caller against `categories.LEAVES`."""
    size = settings.feed_page_size
    # `_feed_sort_at` is this expression in Python; `test_scoring` pins them
    # together, because a cursor minted from one is compared against the other.
    feed_at = func.coalesce(
        Post.publish_at,
        case(
            (Post.kind == "aggregate", func.coalesce(Story.last_item_at, Post.generated_at)),
            else_=Post.generated_at,
        ),
    )
    rank = _rank_expr(feed_at)
    profile_state = await profile.load(session)
    # Load the Story (needed for both kinds: aggregate cards render from it, and the
    # feed_at sort touches it) but NOT its items — an article card reads its banner
    # from the denormalized `Post.banner_url`, so it never needs the story's items.
    # Only aggregate cards render from items; those are batch-loaded below, keyed by
    # story, so an article-heavy page stops dragging in every cluster's items+sources.
    # `rank` is selected alongside the row, not recomputed in Python afterwards:
    # the cursor is compared against this same expression on the next request, and
    # `tanh` is libm — the web container's and Postgres's need not agree in the
    # last bit. A one-ULP disagreement would leave the boundary row just above its
    # own cursor and serve it a second time. Taking the number from the evaluator
    # that will do the comparing removes the question.
    stmt = (
        select(Post, rank.label("rank"))
        .options(selectinload(Post.story))
        .join(Post.story)
        .where(
            Post.status == "published",
            *_visible_now(),
            *blocks.filters(profile_state, Post.story_id, text_columns=(Post.title, Post.summary)),
            *([_category_filter(category)] if category else []),
        )
        .order_by(rank.desc(), Post.id.desc())
        .limit(size + 1)
    )
    if cursor is not None:
        cur_rank, cur_id = cursor
        stmt = stmt.where(or_(rank < cur_rank, and_(rank == cur_rank, Post.id < cur_id)))
    rows = (await session.execute(stmt)).all()
    has_more = len(rows) > size
    rows = rows[:size]
    posts = [row.Post for row in rows]
    await _load_story_items(session, posts)
    next_cursor = None
    if has_more and rows:
        next_cursor = {"at": repr(float(rows[-1].rank)), "id": rows[-1].Post.id}
    return {
        "cards": cards.build_page(posts, await _correspondent_labels(session, posts)),
        "has_more": has_more,
        "next_cursor": next_cursor,
        "first_page": cursor is None,
        "category": category,
        "category_label": categories.label(category) if category else None,
        # One pass for the whole page's controls, not one per card — the buttons
        # and topic chips render in whatever state the reader left them
        # (web.feedback.feed_context).
        "feedback_contexts": await feedback_contexts(session, posts),
    }


async def _items_page(session, cursor: tuple[datetime | None, int] | None = None) -> dict:
    """Raw source items — pre-LLM fallback stream (Phase 1 behavior). Keyset-paged
    for the same reason as `_feed_page` (items are ingested continuously at the
    head). Ordering is `published_at DESC NULLS LAST, id DESC`, so the cursor
    carries a nullable timestamp: a null `at` means the cursor is already inside
    the trailing null-`published_at` region, ordered by id alone."""
    size = settings.feed_page_size
    stmt = (
        select(SourceItem)
        .options(joinedload(SourceItem.source))
        .order_by(SourceItem.published_at.desc().nulls_last(), SourceItem.id.desc())
        .limit(size + 1)
    )
    if cursor is not None:
        cur_at, cur_id = cursor
        if cur_at is not None:
            stmt = stmt.where(
                or_(
                    SourceItem.published_at < cur_at,
                    and_(SourceItem.published_at == cur_at, SourceItem.id < cur_id),
                    SourceItem.published_at.is_(None),
                )
            )
        else:
            stmt = stmt.where(and_(SourceItem.published_at.is_(None), SourceItem.id < cur_id))
    items = (await session.execute(stmt)).scalars().all()
    has_more = len(items) > size
    items = items[:size]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = {
            "at": last.published_at.isoformat() if last.published_at else "",
            "id": last.id,
        }
    return {
        "items": items,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "first_page": cursor is None,
    }


def _feed_cards_sig(page_cards: list[cards.Card]) -> list:
    """The per-card render signature, shared by the full-feed validator
    (`_feed_etag`) and the infinite-scroll one (`_feed_partial_etag`). It is the
    cards themselves: `_feed.html` renders nothing about a card that is not on its
    `Card` (0061), so hashing them covers exactly what is shown. A hand-written
    list of fields stood here before and missed an aggregate's summary and href."""
    return [cards.as_json(card) for card in page_cards]


def _weak_etag(sig: list) -> str:
    payload = json.dumps(sig, default=str, sort_keys=True)
    return 'W/"' + hashlib.md5(payload.encode()).hexdigest() + '"'


def _pagination_sig(page: dict) -> tuple:
    return (page["has_more"], (page["next_cursor"] or {}).get("id"))


def _feedback_sig(page: dict) -> list:
    """The feedback state the cards render (which buttons are active, and the event
    id each active one undoes). Folded into both feed validators: liking a post on
    its article page changes how its FEED card renders, and without this the feed
    would answer the next navigation with a stale 304 showing an inactive button.

    The topic bucket is in here because a rating decides whether a card shows topic
    chips AT ALL, and which direction they carry — so a like recorded elsewhere
    changes the card's markup well beyond one button's `is-active`."""
    contexts = page.get("feedback_contexts") or {}
    sig = []
    for post_id in sorted(contexts):
        context = contexts.get(post_id) or {}
        kinds = sorted((context.get("signals") or {}).items())
        topics = sorted(
            (str(key), value) for key, value in (context.get("topic_signals") or {}).items()
        )
        # Only entries with actual signals: a post whose last signal was undone is
        # indistinguishable from one that never had any, so both must hash alike or
        # an undo would leave the validator permanently shifted.
        if kinds or topics:
            sig.append((post_id, kinds, topics))
    return sig


def _feed_etag(page: dict, block: str | None) -> str:
    """A weak validator over the first feed page's composition, so an unchanged feed
    answers a hard refresh with a 304 and skips the re-render.

    `block` is exactly what `templating.fragment_block` will render — the `content`
    block for a boosted navigation, None for the whole document — so the validator
    names the body that is actually served. A boolean here was the bug: it collapsed
    "htmx wants the fragment" and "htmx's history restore wants the document" into
    one tag over two different bodies (see `fragment_block`)."""
    sig = [
        ("frag", block),
        ("category", page.get("category")),
        *_feed_cards_sig(page["cards"]),
        _pagination_sig(page),
        ("fb", _feedback_sig(page)),
    ]
    return _weak_etag(sig)


def _feed_partial_etag(page: dict) -> str:
    """Validator for `/partials/feed` (the infinite-scroll pages). Unlike the feed
    itself this endpoint has a single representation — it's only ever the `_feed.html`
    fragment, keyed by the cursor already in the URL — so there is no `fragment` /
    `Vary: HX-Request` split. It mirrors the same card fields as the feed, so a
    changed page (an aggregate gains an item, a rewritten article drops out) never
    answers a stale 304, while an unchanged deep page revalidates as a cheap bodyless
    304 and re-scrolls within the freshness window are pure cache hits."""
    return _weak_etag(
        [
            ("category", page.get("category")),
            *_feed_cards_sig(page["cards"]),
            _pagination_sig(page),
            ("fb", _feedback_sig(page)),
        ]
    )


def _items_partial_etag(page: dict) -> str:
    """Validator for `/partials/items` (the pre-pipeline raw-item fallback stream),
    mirroring `_items.html`. Deep pages are effectively append-only below a cursor —
    fresh items land at the head, not below it — so an unchanged page revalidates
    cheaply. Single representation like the feed partial: cursor-keyed, no Vary."""
    sig: list = []
    for item in page["items"]:
        sig.append(
            (
                item.id,
                item.title,
                item.url,
                item.source.name if item.source else None,
                item.published_at.isoformat() if item.published_at else None,
                item.extracted_text,
                item.raw_content,
                _banner_image(item.media_refs),  # same as `_items.html`
            )
        )
    sig.append(_pagination_sig(page))
    return _weak_etag(sig)


# These HTML pages mutate in place at a stable URL (a QA revision / rewrite; a new
# cluster item; a pipeline run), so they can't be `immutable` like the fingerprinted
# static assets — but they must still make the boosted-htmx prefetch (preload
# extension) pay off, which for boosted links means warming the browser HTTP cache
# (the extension does not replay stored HTML; it relies purely on the cache).
#
# `max-age=0, stale-while-revalidate=N` is the honest way to express that:
#   * `max-age=0` — the entry is stale the instant it's stored, so EVERY navigation
#     revalidates against the ETag. There is no blind trust window that suppresses a
#     pipeline run / QA revision (which a plain `max-age=30` would).
#   * `stale-while-revalidate=N` — but within N seconds of going stale, the browser
#     may render the cached copy WITHOUT blocking while it revalidates in the
#     background. So the hover-prefetch → click paints with no network wait, and the
#     background 304 (or 200) keeps the cache correct for the next navigation.
# The prefetch stays instant; freshness is never guessed, only deferred by a beat.
# `private` because it's a single-user app; the ETag drives every revalidation.
_HTML_CACHE_CONTROL = (
    f"private, max-age=0, stale-while-revalidate={settings.html_cache_swr_seconds}"
)


# Both headers, because both change the body: `HX-Request` splits document from
# fragment, and `HX-Target` says WHICH region a boosted request wants — an htmx
# history-restore sends `HX-Request` with no target and must get the whole document.
# Keying on `HX-Request` alone put those two bodies in one cache entry.
# User-Agent because the app's WebView gets a document without the site header
# (templating.in_app). One client never changes its agent, so no cache splits.
_HTML_VARY = "HX-Request, HX-Target, User-Agent"


def _conditional_response(
    request: Request, etag: str, vary: str | None = _HTML_VARY
) -> Response | None:
    """If the request already holds this exact representation (`If-None-Match`),
    return a bodyless 304 carrying the same validators; otherwise None (render and
    tag normally). `Vary` keeps the full-document and boosted-fragment
    representations as separate cache entries under the one URL; the partials pass
    `vary=None` because they have only one representation (always the fragment)."""
    if request.headers.get("if-none-match") == etag:
        headers = {"ETag": etag, "Cache-Control": _HTML_CACHE_CONTROL}
        if vary:
            headers["Vary"] = vary
        return Response(status_code=304, headers=headers)
    return None


def _apply_validators(response: Response, etag: str, vary: str | None = _HTML_VARY) -> Response:
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = _HTML_CACHE_CONTROL
    if vary:
        response.headers.setdefault("Vary", vary)
    return response


def _valid_category(category: str | None) -> str | None:
    if category is None or category == "":
        return None
    if not categories.is_leaf(category):
        raise HTTPException(status_code=404, detail=f"No category {category!r}")
    return category


@app.get("/", response_class=HTMLResponse)
async def feed(request: Request):
    return await _feed_response(request, None)


# One feed per section (0066). A path rather than a query string, so the section
# is a page of its own in history, and `:path` because a sub-section's slug holds
# a slash (`technology/ai`).
@app.get("/category/{category:path}", response_class=HTMLResponse)
async def category_feed(request: Request, category: str):
    return await _feed_response(request, _valid_category(category.strip("/")))


async def _feed_response(request: Request, category: str | None):
    async with SessionLocal() as session:
        page = await _feed_page(session, category=category)
        # Before the pipeline has produced anything, fall back to raw items so
        # the feed is useful from day one. Not on a section page: an empty
        # section is a section with nothing filed in it, and says so.
        fallback = None
        if not page["cards"] and category is None:
            fallback = await _items_page(session)

    # Conditional GET for the composed feed — for BOTH representations (full document
    # and boosted-htmx fragment), so in-app navigation to "/" (the Episteme home
    # button) and its prefetch both hit the cache. The etag folds in the block the
    # render will emit, so no entry can satisfy a conditional request for a different
    # representation. Skipped only for the raw-item fallback, which churns with every
    # ingest and isn't worth a validator.
    etag = None
    if fallback is None:
        etag = _feed_etag(page, block=fragment_block(request, "feed.html"))
        not_modified = _conditional_response(request, etag)
        if not_modified is not None:
            return not_modified

    response = render(
        request,
        "feed.html",
        # Spread, so `_feed.html` reads the same names here and in the partial.
        {**page, "fallback": fallback, "category_nav": _category_nav(category)},
    )
    return _apply_validators(response, etag) if etag else response


def _post_page_etag(
    post: Post,
    title: str | None,
    sections: list[dict],
    filing: tuple,
    voices,
    default_voice,
    tts_configured,
    block: str | None,
    feedback_ctx: dict,
) -> str:
    """A weak validator for a post's page, covering everything the render reads.

    Only a self-rendering post gets this far (0047): one that stores an href
    redirects before the page is built. The title and sections are the ones
    `web/pages.py` derived, which for an aggregate come from its story's items
    (0066), so an item joining the cluster moves the validator as a QA revision
    of an article's `sections` does. Plus the post's own columns and the
    narration controls (voice catalog + default + tts-configured).

    `block` is what `templating.fragment_block` will render (the `content` block for
    a boosted navigation, None for the whole document), folded into the hash so two
    representations of this URL can never share a conditional-request match."""
    payload_obj = {
        "frag": block,
        "id": post.id,
        "kind": post.kind,
        "status": post.status,
        "gen": post.generated_at.isoformat() if post.generated_at else None,
        "q": post.quality_score,
        "title": title,
        "summary": post.summary,
        "difficulty": post.difficulty,
        "reading": post.reading_time_minutes,
        "topics": post.topics,
        "sections": sections,
        # The verdict and the category, which live on the story (0066).
        "filing": filing,
        "voices": [(v.id, v.label, v.enabled) for v in voices],
        "default_voice": default_voice,
        "tts": tts_configured,
        # The feedback controls render from the database, so their state is part of
        # the page: a signal recorded from the FEED card must invalidate this page
        # too. Topic/source rows are included because the article page renders the
        # full control set, not just like/dislike/save.
        "feedback": [
            sorted(feedback_ctx.get("signals", {}).items()),
            sorted(
                (str(key), value) for key, value in feedback_ctx.get("topic_signals", {}).items()
            ),
            sorted(feedback_ctx.get("source_signals", {}).items()),
            feedback_ctx.get("post_topics"),
            feedback_ctx.get("post_sources"),
        ],
    }
    payload = json.dumps(payload_obj, default=str, sort_keys=True)
    return 'W/"' + hashlib.md5(payload.encode()).hexdigest() + '"'


@app.get("/post/{post_id}", response_class=HTMLResponse)
async def post_view(request: Request, post_id: int):
    async with SessionLocal() as session:
        post = await session.get(Post, post_id)
        if post is None:
            raise HTTPException(status_code=404)
        # An aggregate's page is its story's items (0066); an article reads none,
        # but every kind that renders reads its story, below the redirect, for
        # the verdict and the category.
        items: list[SourceItem] = []
        if POST_KINDS[post.kind].renders == "items":
            story = (
                await session.execute(
                    select(Story)
                    .options(selectinload(Story.items).joinedload(SourceItem.source))
                    .where(Story.id == post.story_id)
                )
            ).scalar_one()
            items = list(story.items)
        # A post that stores an href does not render (0047). /post/{id} is still
        # its identity, so search results, provenance and the assistant keep
        # linking here, and here resolves to wherever the content actually lives.
        if post.href is not None:
            # 302, not 301: `cluster_items` may re-point a card at a better
            # primary item, and a permanent redirect would outlive the change in
            # every browser that ever saw it.
            # `HX-Redirect` because an in-app boosted click arrives as a fetch,
            # and a fetch that follows a cross-origin redirect fails on CORS
            # instead of navigating. htmx reads the header and navigates.
            if request.headers.get("HX-Request") == "true":
                return Response(status_code=204, headers={"HX-Redirect": post.href})
            return RedirectResponse(post.href, status_code=302)
        if POST_KINDS[post.kind].renders != "items":
            story = await session.get(Story, post.story_id)
        # One query for the catalog; the default is derived from it (was a second
        # identical `default_voice_id` query — it calls `list_voices` internally).
        voices = tts_providers.playable(await list_voices(session))
        default_voice = pick_default(voices, settings.tts_default_voice)
        # The full control set (topics + sources, not just like/dislike/save), built
        # by the same function the htmx swap uses so a click can't render a page the
        # server would have rendered differently.
        feedback_ctx = await feedback_context(session, post_id)
    tts_configured = bool(voices)

    # Conditional GET for both representations (full document + boosted-htmx
    # fragment): the etag folds in everything the render reads (the post's own
    # columns + narration controls) plus the block being emitted, so it changes
    # exactly when the page would and no entry can satisfy a request for a
    # different representation. This is what makes in-app article
    # navigation and the hover-prefetch cacheable; continuous-mode `fetch("/post/N")`
    # (no HX headers) and hard refreshes also benefit.
    page_title = pages.title(post, items)
    page_sections = pages.sections(post, items)
    check = cards.check_of(post.kind, story)
    category, category_label = cards.category_of(story)
    etag = _post_page_etag(
        post,
        page_title,
        page_sections,
        (check, category),
        voices,
        default_voice,
        tts_configured,
        fragment_block(request, "post.html"),
        feedback_ctx,
    )
    not_modified = _conditional_response(request, etag)
    if not_modified is not None:
        return not_modified

    response = render(
        request,
        "post.html",
        {
            "post": post,
            "title": page_title,
            "sections": page_sections,
            "inlined": POST_KINDS[post.kind].renders == "items",
            "outlets": list(dict.fromkeys(item.source.name for item in items)),
            "check": check,
            "category": category,
            "category_label": category_label,
            "voices": voices,
            "default_voice": default_voice,
            "tts_configured": tts_configured,
            "fb": feedback_ctx,
        },
    )
    return _apply_validators(response, etag)


def _provenance_etag(post: dict, calls: list, block: str | None) -> str:
    """Validator for a post's provenance page. `llm_calls` rows are append-only and
    immutable once written, so `(id, post_id, pinned)` per call fully detects any
    change the page would show — a new call, a re-stamp onto this post, or a pin
    toggle — while the post's own pin / status / archival / score drive its header.
    This is the most cache-stable HTML page in the app (a completed post's calls
    never change again), and it is hover-prefetchable from every feed card's
    `provenance` link. `block` splits the boosted-htmx representation from the
    full document, exactly like the feed and post pages."""
    sig = {
        "frag": block,
        "post": (
            post["id"],
            post.get("status"),
            post.get("archived_at"),
            post.get("pinned"),
            post.get("quality_score"),
            post.get("generated_at"),
        ),
        "calls": [(c["id"], c.get("post_id"), c.get("pinned")) for c in calls],
    }
    return _weak_etag(sig)


@app.get("/post/{post_id}/provenance", response_class=HTMLResponse)
async def post_provenance(request: Request, post_id: int):
    """Provenance of THIS post version: its stamped LLM calls plus the shared
    story-level ones. Other versions (archived or newer) link to their own page."""
    async with SessionLocal() as session:
        story_id = (
            await session.execute(select(Post.story_id).where(Post.id == post_id))
        ).scalar_one_or_none()
    if story_id is None:
        raise HTTPException(status_code=404)
    story = await api_story(story_id)
    post = next(p for p in story["posts"] if p["id"] == post_id)
    calls = await api_post_llm_calls(post_id, full=True)

    # Conditional GET for both representations. The page is near-immutable (a
    # completed post's calls never change), so the etag holds across sessions and the
    # feed's hover-prefetch of the `provenance` link becomes a real cache hit.
    etag = _provenance_etag(post, calls, block=fragment_block(request, "post_provenance.html"))
    not_modified = _conditional_response(request, etag)
    if not_modified is not None:
        return not_modified

    response = render(
        request,
        "post_provenance.html",
        {
            "post": post,
            "story": story,
            "groups": _group_calls(calls),
            "totals": {
                "calls": len(calls),
                "prompt_tokens": sum(c["prompt_tokens"] or 0 for c in calls),
                "completion_tokens": sum(c["completion_tokens"] or 0 for c in calls),
                "duration_ms": sum(c["duration_ms"] or 0 for c in calls),
            },
        },
    )
    return _apply_validators(response, etag)


def _feed_cursor(cursor_at: str | None, cursor_id: int | None) -> tuple[float, int] | None:
    """The cursor is the last rendered row's rank (a float, see `_rank_expr`).
    `cursor_at` keeps its name so an in-flight sentinel URL from an older page
    doesn't 500; a malformed value just serves the head."""
    if not cursor_at or cursor_id is None:
        return None
    try:
        return (float(cursor_at), cursor_id)
    except ValueError:
        return None


@app.get("/partials/feed", response_class=HTMLResponse)
async def feed_partial(
    request: Request,
    cursor_at: str | None = None,
    cursor_id: int | None = None,
    category: str | None = None,
):
    category = _valid_category(category)
    async with SessionLocal() as session:
        context = await _feed_page(
            session, cursor=_feed_cursor(cursor_at, cursor_id), category=category
        )
    # Single representation (always the fragment, cursor-keyed) → no Vary: HX-Request.
    # The ETag makes a re-fetched deep page a cheap 304; the short max-age lets a
    # re-scroll within the window hit the cache with no network round trip at all.
    etag = _feed_partial_etag(context)
    not_modified = _conditional_response(request, etag, vary=None)
    if not_modified is not None:
        return not_modified
    response = templates.TemplateResponse(request, "_feed.html", context)
    return _apply_validators(response, etag, vary=None)


def _card_feedback(context: dict) -> dict:
    """A card's feedback state as JSON: each recorded signal carries its event id,
    so the client undoes exactly that event (`DELETE /api/feedback/{id}`), the
    same way `_feedback.html` does."""
    topic_signals = context["topic_signals"]
    return {
        "signals": context["signals"],
        "topics": [
            {
                "label": entry["label"],
                "slug": entry["slug"],
                "more": topic_signals.get((entry["slug"], "more_topic")),
                "less": topic_signals.get((entry["slug"], "less_topic")),
            }
            for entry in context["post_topics"]
        ],
    }


# The JSON twin of `/partials/feed`, for the Android app (0061). Declared on `app`
# rather than the `/api` router because `_feed_page` lives here and api.py is
# imported by this module. Same page, same cards, same cursor.
@app.get("/api/feed")
async def api_feed(
    cursor_at: str | None = None, cursor_id: int | None = None, category: str | None = None
):
    category = _valid_category(category)
    async with SessionLocal() as session:
        page = await _feed_page(
            session, cursor=_feed_cursor(cursor_at, cursor_id), category=category
        )
    return {
        "cards": [
            {
                **cards.as_json(card),
                "feedback": _card_feedback(page["feedback_contexts"][card.post_id]),
            }
            for card in page["cards"]
        ],
        "next_cursor": page["next_cursor"],
    }


# One card's feedback state, re-read after every tap. The app never tracks the
# controls' state itself, for the same reason `_feedback.html` swaps itself back
# in from the database: what is shown is what was recorded.
@app.get("/api/posts/{post_id}/feedback")
async def api_post_feedback(post_id: int):
    async with SessionLocal() as session:
        return _card_feedback(await feedback_context(session, post_id, "card"))


@app.get("/partials/items", response_class=HTMLResponse)
async def items_partial(
    request: Request,
    cursor_at: str | None = None,
    cursor_id: int | None = None,
):
    # An empty `cursor_at` with an id is the null-`published_at` region cursor.
    cursor = None
    if cursor_id is not None:
        at = datetime.fromisoformat(cursor_at) if cursor_at else None
        cursor = (at, cursor_id)
    async with SessionLocal() as session:
        context = await _items_page(session, cursor=cursor)
    # Same single-representation caching as the feed partial (see feed_partial).
    etag = _items_partial_etag(context)
    not_modified = _conditional_response(request, etag, vary=None)
    if not_modified is not None:
        return not_modified
    response = templates.TemplateResponse(request, "_items.html", context)
    return _apply_validators(response, etag, vary=None)


@app.get("/health")
async def health():
    async with SessionLocal() as session:
        await session.execute(text("SELECT 1"))
    return {"status": "ok"}
