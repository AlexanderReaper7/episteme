import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from ..config import settings
from ..db import SessionLocal
from ..ingest import content_hash, get_adapter
from ..ingest.base import RawItem
from ..ingest.http import FetchError, escalate_mode, parse_retry_after
from ..models import Correspondent, Source, SourceItem
from .app import app

log = logging.getLogger("episteme.worker")

# A refusal another transport may get past, so these escalate the source's mode.
BLOCKED_STATUSES = (403, 429)


def _since(source: Source) -> datetime:
    """The oldest entry a fetch keeps. A source never fetched before has no
    `last_fetched_at`, and without this bound its first fetch kept the whole feed
    and fetched every page in it: 1287 for OpenAI's, back to April for SVT's
    ekonomi (0063). An item older than the cluster window could only ever start a
    story of its own, so the window is also the bound."""
    return source.last_fetched_at or datetime.now(UTC) - timedelta(
        days=settings.cluster_window_days
    )


async def _fetch_with_escalation(adapter, source: Source) -> list[RawItem]:
    """Fetch a source, escalating its HTTP mode past a block once (policy: a
    source that fails politely gets stronger, still-non-destructive means before
    we cool it down). Persists the working mode onto the source so the next run
    starts there. Raises FetchError if even the escalated attempt is blocked.

    A mode that failed is kept only when it was blocked and a stronger one is left
    to try next time. Kept regardless, one 429 moved Phys.org to the browser, which
    its server answers with a 400, and nothing ever moved it back: seven weeks
    without an article from a feed that `impersonate` read (2026-12-26)."""
    try:
        return await adapter.fetch(source, _since(source))
    except FetchError as exc:
        stronger = escalate_mode(source.config.get("http_mode"))
        if exc.status_code not in BLOCKED_STATUSES or not settings.http_escalate_on_block:
            raise
        if stronger is None:
            raise  # already at the strongest mode
        log.warning(
            "Source %r blocked (%d); escalating http_mode to %r and retrying",
            source.name,
            exc.status_code,
            stronger,
        )
        before = source.config
        source.config = {**before, "http_mode": stronger}
        try:
            return await adapter.fetch(source, _since(source))
        except Exception as retry_exc:
            blocked = (
                isinstance(retry_exc, FetchError) and retry_exc.status_code in BLOCKED_STATUSES
            )
            if not blocked or escalate_mode(stronger) is None:
                source.config = before
            if blocked:
                raise
            # The source refused us, and the stronger mode failing some other way
            # does not unsay it: the block is what earns the cooldown that stops
            # the retries. Before 2026-11-03 it was lost here, and Phys.org was
            # asked again three times every half hour for weeks.
            raise exc from retry_exc


def cooldown_seconds(exc: FetchError | TimeoutError) -> int | None:
    """How long a source that failed with `exc` is left alone, or None when the
    job queue may retry at once. A 429 is an explicit "slow down"; a 403 that
    survived escalation and a 400 are answers the next attempt would get just the
    same; a timeout is a server that cannot keep up. In each case retrying is more
    volume against a site that is not serving us (0005)."""
    if isinstance(exc, TimeoutError):
        return settings.rate_limit_cooldown_seconds
    if exc.status_code != 400 and exc.status_code not in BLOCKED_STATUSES:
        return None
    return parse_retry_after(exc.headers.get("Retry-After")) or settings.rate_limit_cooldown_seconds


@app.task(name="episteme.ingest_source", retry=2)
async def ingest_source(source_id: int) -> None:
    """Fetch one source, extract full text for new items, store them."""
    async with SessionLocal() as session:
        source = await session.get(Source, source_id)
        if source is None or not source.enabled:
            return
        now = datetime.now(UTC)
        if source.cooldown_until is not None and source.cooldown_until > now:
            log.info(
                "Source %r cooling down until %s; skipping", source.name, source.cooldown_until
            )
            return

        adapter = get_adapter(source.type_name)
        try:
            raw_items = await _fetch_with_escalation(adapter, source)
        except (FetchError, TimeoutError) as exc:
            seconds = cooldown_seconds(exc)
            if seconds is None:
                raise
            # Retrying now makes it worse, so a later run picks it up and /admin
            # shows the cooldown. Any http_mode escalation is committed alongside
            # it, so the next attempt starts in the stronger mode.
            source.cooldown_until = now + timedelta(seconds=seconds)
            await session.commit()
            log.warning("Source %r failed (%s); cooling down for %ds", source.name, exc, seconds)
            return

        # Skip items we already have before paying for full-text extraction.
        hashes = {content_hash(item.url): item for item in raw_items}
        existing = set(
            (
                await session.execute(select(SourceItem.hash).where(SourceItem.hash.in_(hashes)))
            ).scalars()
        )

        # No pacing here: the global throttle in ingest.http spaces out every
        # outbound request, including each extraction fetch below.
        stored = 0
        for item_hash, raw in hashes.items():
            if item_hash in existing:
                continue
            fetch_status = "extracted"
            extracted_text = None
            title, published_at = raw.title, raw.published_at
            media_refs = list(raw.media_refs)
            try:
                extracted = await adapter.extract(raw, source)
                extracted_text = extracted.text
                title = title or extracted.title
                published_at = published_at or extracted.published_at
                seen_urls = {ref.get("url") for ref in media_refs}
                media_refs.extend(
                    ref for ref in extracted.media_refs if ref.get("url") not in seen_urls
                )
                if not extracted_text:
                    fetch_status = "extract_empty"
            except Exception as exc:
                fetch_status = "extract_failed"
                log.warning("Extraction failed for %s: %s", raw.url, exc)

            # ON CONFLICT guards against a concurrent run of the same source.
            await session.execute(
                insert(SourceItem)
                .values(
                    source_id=source.id,
                    url=raw.url,
                    hash=item_hash,
                    title=title,
                    author=raw.author,
                    published_at=published_at,
                    raw_content=raw.summary,
                    extracted_text=extracted_text,
                    media_refs=media_refs,
                    fetch_status=fetch_status,
                )
                .on_conflict_do_nothing(index_elements=["hash"])
            )
            stored += 1

        source.last_fetched_at = datetime.now(UTC)
        await session.commit()
        log.info("Source %r: %d fetched, %d new", source.name, len(raw_items), stored)


def _due_for_scheduled_fetch(source: Source, now: datetime) -> bool:
    """Per-source poll interval (`fetch_interval_minutes` config): a source with a
    touchy rate limiter can be polled less often than the global ingest cron. Only
    the scheduled path honors it — a manual defer of ingest_source still forces."""
    try:
        interval = float(source.config.get("fetch_interval_minutes", 0))
    except (TypeError, ValueError):
        return True
    if interval <= 0 or source.last_fetched_at is None:
        return True
    return source.last_fetched_at + timedelta(minutes=interval) <= now


def not_a_correspondents_source():
    """**A correspondent's sources are read by the correspondent, never here** (0046).

    They are ordinary `sources` rows so each site keeps its own cooldown, cache
    validators and enabled flag, but their adapter fetches nothing and their
    schedule is the correspondent's, so polling them would be four no-op jobs
    every half hour.

    One clause against the `correspondents` table rather than a registry lookup,
    so it covers a configured correspondent whose plugin is not installed as well
    as one that is. It is a named function rather than a line inside the query so
    that a test can hold the rule itself.
    """
    return Source.type_name.not_in(select(Correspondent.slug))


@app.task(name="episteme.ingest_all")
async def ingest_all() -> None:
    """Defer an ingest_source job for every enabled, non-cooling-down source
    that is due per its own fetch interval, minus every correspondent's own
    sources (`not_a_correspondents_source`).
    """
    now = datetime.now(UTC)
    async with SessionLocal() as session:
        sources = (
            (
                await session.execute(
                    select(Source).where(
                        Source.enabled,
                        not_a_correspondents_source(),
                        or_(
                            Source.cooldown_until.is_(None),
                            Source.cooldown_until <= now,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        source_ids = [s.id for s in sources if _due_for_scheduled_fetch(s, now)]
    for source_id in source_ids:
        await ingest_source.defer_async(source_id=source_id)
    log.info("Deferred ingestion for %d sources", len(source_ids))


@app.periodic(cron=settings.ingest_cron)
@app.task(name="episteme.scheduled_ingest")
async def scheduled_ingest(timestamp: int) -> None:
    await ingest_all.defer_async()
