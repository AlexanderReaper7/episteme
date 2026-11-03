"""Auto-escalation policy: a source blocked in `polite` mode is bumped to
`impersonate` and retried once, and the working mode is persisted onto it."""

import httpx
import pytest

from episteme.ingest.base import RawItem
from episteme.ingest.http import FetchError
from episteme.models import Source
from episteme.config import settings
from episteme.worker.tasks import _fetch_with_escalation, block_cooldown_seconds


class FakeAdapter:
    """Records the http_mode present on each fetch attempt and 429s until the
    source reaches `succeed_mode`."""

    def __init__(self, succeed_mode: str | None) -> None:
        self.succeed_mode = succeed_mode
        self.modes_seen: list[str] = []

    async def fetch(self, source: Source, since) -> list[RawItem]:
        mode = source.config.get("http_mode", "polite")
        self.modes_seen.append(mode)
        if self.succeed_mode is None or mode != self.succeed_mode:
            raise FetchError(429, httpx.Headers())
        return [RawItem(url="https://example.org/a")]


def _source() -> Source:
    return Source(type_name="rss", name="S", config={"feed_url": "https://example.org/feed"})


async def test_escalates_to_impersonate_and_persists():
    adapter = FakeAdapter(succeed_mode="impersonate")
    source = _source()

    items = await _fetch_with_escalation(adapter, source)

    assert len(items) == 1
    assert adapter.modes_seen == ["polite", "impersonate"]  # tried honest first
    assert source.config["http_mode"] == "impersonate"  # persisted for next run


async def test_no_escalation_when_polite_succeeds():
    adapter = FakeAdapter(succeed_mode="polite")
    source = _source()

    await _fetch_with_escalation(adapter, source)

    assert adapter.modes_seen == ["polite"]
    assert "http_mode" not in source.config  # stays honest, untouched


async def test_reraises_when_strongest_mode_still_blocked():
    adapter = FakeAdapter(succeed_mode=None)  # blocks in every mode
    source = _source()
    source.config = {**source.config, "http_mode": "browser"}

    with pytest.raises(FetchError):
        await _fetch_with_escalation(adapter, source)
    assert adapter.modes_seen == ["browser"]  # no pointless re-tries past the top


async def test_impersonate_blocked_escalates_to_the_browser():
    adapter = FakeAdapter(succeed_mode="browser")
    source = _source()
    source.config = {**source.config, "http_mode": "impersonate"}

    await _fetch_with_escalation(adapter, source)

    assert adapter.modes_seen == ["impersonate", "browser"]
    assert source.config["http_mode"] == "browser"


async def test_non_block_error_is_not_escalated():
    """A 500 is the server's problem, not our fingerprint — don't escalate."""

    class ServerErrorAdapter:
        modes_seen: list[str] = []

        async def fetch(self, source, since):
            self.modes_seen.append(source.config.get("http_mode", "polite"))
            raise FetchError(500, httpx.Headers())

    adapter = ServerErrorAdapter()
    with pytest.raises(FetchError):
        await _fetch_with_escalation(adapter, _source())
    assert adapter.modes_seen == ["polite"]  # tried once, no escalation


@pytest.mark.parametrize("failure", [FetchError(599, httpx.Headers()), TimeoutError("navigation")])
async def test_the_block_is_what_is_raised_when_the_stronger_mode_fails_otherwise(failure):
    """Seen live 2026-11-03: Phys.org 429s `impersonate`, the browser fails some
    other way, and the 429 that would have cooled the source down was lost."""

    class Adapter:
        modes_seen: list[str] = []

        async def fetch(self, source, since):
            self.modes_seen.append(source.config.get("http_mode", "polite"))
            if source.config.get("http_mode") == "browser":
                raise failure
            raise FetchError(429, httpx.Headers({"Retry-After": "120"}))

    source = _source()
    source.config = {**source.config, "http_mode": "impersonate"}
    with pytest.raises(FetchError) as raised:
        await _fetch_with_escalation(Adapter(), source)
    assert raised.value.status_code == 429
    assert block_cooldown_seconds(raised.value) == 120


def test_a_refusal_cools_down_like_a_rate_limit_and_a_server_error_does_not():
    default = settings.rate_limit_cooldown_seconds
    assert block_cooldown_seconds(FetchError(403, httpx.Headers())) == default
    assert block_cooldown_seconds(FetchError(429, httpx.Headers())) == default
    assert block_cooldown_seconds(FetchError(429, httpx.Headers({"Retry-After": "60"}))) == 60
    assert block_cooldown_seconds(FetchError(500, httpx.Headers())) is None
