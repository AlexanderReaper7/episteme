import gzip
import threading
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

import episteme.ingest.http as polite_http
from episteme.config import settings
from episteme.ingest.http import (
    FetchError,
    FetchResponse,
    ResponseTooLarge,
    escalate_mode,
    normalize_mode,
    parse_retry_after,
    polite_get,
    polite_wait,
    user_agent,
)


def test_parse_retry_after_seconds():
    assert parse_retry_after("120") == 120


def test_parse_retry_after_http_date():
    future = datetime.now(UTC) + timedelta(seconds=300)
    result = parse_retry_after(format_datetime(future, usegmt=True))
    assert result is not None
    assert 290 <= result <= 300


def test_parse_retry_after_past_date_clamps_to_zero():
    past = datetime.now(UTC) - timedelta(seconds=300)
    assert parse_retry_after(format_datetime(past, usegmt=True)) == 0


def test_parse_retry_after_invalid():
    assert parse_retry_after(None) is None
    assert parse_retry_after("soonish") is None


def test_user_agent_has_no_contact_by_default(monkeypatch):
    monkeypatch.setattr(settings, "http_contact", "")
    assert "mailto" not in user_agent()
    assert user_agent() == settings.http_user_agent


def test_user_agent_appends_contact_when_set(monkeypatch):
    monkeypatch.setattr(settings, "http_contact", "ops@example.org")
    assert user_agent() == f"{settings.http_user_agent} +mailto:ops@example.org"


def test_normalize_mode_defaults_to_polite():
    """Unknown/absent modes fall back to the honest transport, never impersonate."""
    assert normalize_mode(None) == "polite"
    assert normalize_mode("") == "polite"
    assert normalize_mode("nonsense") == "polite"
    assert normalize_mode("impersonate") == "impersonate"
    assert normalize_mode("browser") == "browser"


def test_escalate_mode_walks_the_ladder_then_stops():
    assert escalate_mode("polite") == "impersonate"
    assert escalate_mode(None) == "impersonate"  # unknown normalizes to polite first
    assert escalate_mode("impersonate") == "browser"
    assert escalate_mode("browser") is None  # already strongest


async def test_polite_wait_enforces_per_host_gap(monkeypatch):
    """The Phys.org lever: a source with `min_request_gap_seconds` gets extra
    spacing between requests to ITS host, without slowing other hosts."""
    monkeypatch.setattr(settings, "polite_delay_min_seconds", 0.0)
    monkeypatch.setattr(settings, "polite_delay_mean_seconds", 0.0)
    monkeypatch.setattr(settings, "polite_delay_stddev_seconds", 0.0)
    monkeypatch.setattr(polite_http, "_last_request_at", 0.0)
    monkeypatch.setattr(polite_http, "_host_last_request_at", {})

    start = time.monotonic()
    await polite_wait("slow.example", 0.3)  # first request to the host: no wait
    await polite_wait("other.example", 0.3)  # different host: unaffected
    await polite_wait(None, 0.0)  # no host key (research/search): unaffected
    elapsed_others = time.monotonic() - start
    await polite_wait("slow.example", 0.3)  # same host again: waits out the gap
    elapsed_same = time.monotonic() - start

    assert elapsed_others < 0.15
    assert elapsed_same >= 0.28


def test_fetch_response_raises_only_on_error_status():
    ok = FetchResponse(200, b"body", "body", httpx.Headers())
    ok.raise_for_status()  # no raise

    not_modified = FetchResponse(304, b"", "", httpx.Headers())
    not_modified.raise_for_status()  # 304 is not an error

    with pytest.raises(FetchError) as exc:
        FetchResponse(429, b"", "", httpx.Headers({"Retry-After": "60"})).raise_for_status()
    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"] == "60"


class _Site(BaseHTTPRequestHandler):
    """A real socket to fetch from: what is tested below is how each transport
    behaves while a reply is arriving, which a fake response cannot show."""

    def do_GET(self):
        with suppress(ConnectionError):
            getattr(self, "_" + self.path.strip("/"))()

    def _reply(self, body: bytes, **headers: str):
        self.send_response(200)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _page(self):
        self._reply("smörgås".encode("latin-1"), Content_Type="text/html; charset=iso-8859-1")

    def _inflates(self):
        self._reply(gzip.compress(b"0" * 1_000_000), Content_Encoding="gzip")

    def _silent(self):
        time.sleep(1.5)

    def _dribbles(self):
        self.send_response(200)
        self.send_header("Content-Length", "1000")
        self.end_headers()
        for _ in range(30):
            self.wfile.write(b"0")
            self.wfile.flush()
            time.sleep(0.1)

    def log_message(self, *args):
        pass


@pytest.fixture
def site(monkeypatch):
    for name in ("min", "mean", "stddev"):
        monkeypatch.setattr(settings, f"polite_delay_{name}_seconds", 0.0)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.mark.parametrize("mode", ["polite", "impersonate"])
async def test_a_page_is_read_in_its_own_charset(site, mode):
    response = await polite_get(f"{site}/page", mode=mode)
    assert (response.status_code, response.text) == (200, "smörgås")
    assert response.content == "smörgås".encode("latin-1")


@pytest.mark.parametrize("mode", ["polite", "impersonate"])
async def test_a_body_is_dropped_once_its_decoded_size_passes_the_cap(site, mode, monkeypatch):
    """The 1 kB on the wire is not what counts: it unpacks to a megabyte."""
    assert len((await polite_get(f"{site}/inflates", mode=mode)).content) == 1_000_000
    monkeypatch.setattr(settings, "http_max_response_bytes", 200_000)
    with pytest.raises(ResponseTooLarge):
        await polite_get(f"{site}/inflates", mode=mode)


async def test_a_reply_that_keeps_dribbling_is_cut_off_at_the_total_limit(site, monkeypatch):
    """httpx's timeout restarts with every byte, so alone it waits this one out."""
    monkeypatch.setattr(settings, "http_total_timeout_seconds", 0.5)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        await polite_get(f"{site}/dribbles")
    assert time.monotonic() - start < 1.5


@pytest.mark.parametrize("mode", ["polite", "impersonate"])
async def test_every_transport_reports_a_timeout_the_same_way(site, mode, monkeypatch):
    """The ingest task decides on `TimeoutError` without knowing which client ran."""
    monkeypatch.setattr(settings, "http_timeout_seconds", 0.3)
    with pytest.raises(TimeoutError):
        await polite_get(f"{site}/silent", mode=mode)
