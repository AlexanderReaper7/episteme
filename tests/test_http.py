import gzip
import socket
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
from episteme.ingest import addresses
from episteme.ingest.addresses import AddressRefused, public_addresses
from episteme.ingest.http import (
    BotCheck,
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

    def _redirect(self, location: str, **headers: str):
        self.send_response(302)
        self.send_header("Location", location)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _moved(self):
        self._redirect("/echo", Set_Cookie="visited=yes; Path=/")

    def _echo(self):
        host, cookie = self.headers["Host"], self.headers.get("Cookie")
        self._reply(f"{host} {cookie}".encode())

    def _inward(self):
        self._redirect(f"http://127.0.0.1:{self.server.server_port}/page")

    def _loop(self):
        self._redirect("/loop")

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


@pytest.mark.parametrize("mode", ["polite", "impersonate"])
async def test_a_redirect_keeps_its_cookie_and_reports_where_it_landed(site, mode):
    """Nature sends every article through a chain that sets a cookie and reads it
    back, so a hop that forgot the last one's cookies would not get the article."""
    response = await polite_get(f"{site}/moved", mode=mode)
    assert response.url == f"{site}/echo"
    assert response.text == f"{site.removeprefix('http://')} visited=yes"
    unfollowed = await polite_get(f"{site}/moved", mode=mode, follow_redirects=False)
    assert (unfollowed.status_code, unfollowed.url) == (302, f"{site}/moved")


async def test_a_redirect_loop_ends(site):
    with pytest.raises(polite_http.TooManyRedirects):
        await polite_get(f"{site}/loop")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",  # loopback
        "http://10.0.0.5/x",  # private
        "http://192.168.1.10/",  # private
        "http://169.254.169.254/latest/meta-data",  # cloud metadata (link-local)
        "http://100.64.0.1/",  # CGNAT / Tailscale range
        "http://[::1]/",  # IPv6 loopback
        "ftp://example.com/x",  # scheme not allowed
        "file:///etc/passwd",  # scheme not allowed
        "https:///nohost",  # no host
        "http://[::1/",  # not a URL at all
    ],
)
async def test_only_public_addresses_are_fetched_for_a_link(url):
    with pytest.raises(AddressRefused):
        await public_addresses(url)


async def test_one_private_address_refuses_the_whole_host(monkeypatch):
    def resolve(*answers):
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in answers]
        monkeypatch.setattr(addresses.socket, "getaddrinfo", lambda *a, **kw: infos)

    resolve("93.184.216.34", "93.184.216.35")
    assert await public_addresses("https://example.com/") == ["93.184.216.34", "93.184.216.35"]
    resolve("93.184.216.34", "10.0.0.5")
    with pytest.raises(AddressRefused):
        await public_addresses("https://example.com/")


@pytest.mark.parametrize("mode", ["polite", "impersonate"])
async def test_a_link_connects_to_the_vetted_address_on_every_hop(site, mode, monkeypatch):
    """`public.test` exists in no DNS, so reaching the site at all shows the request
    went to the address the check returned, under the name the link carried."""

    async def vet(url):
        if "//public.test" in url:
            return ["127.0.0.1"]
        raise AddressRefused(url)

    monkeypatch.setattr(polite_http, "public_addresses", vet)
    port = site.rsplit(":", 1)[1]
    link = f"http://public.test:{port}"

    response = await polite_get(f"{link}/moved", mode=mode, public_only=True)
    assert response.text == f"public.test:{port} visited=yes"
    assert response.url == f"{link}/echo"
    with pytest.raises(AddressRefused):
        await polite_get(f"{link}/inward", mode=mode, public_only=True)


async def test_the_certificate_is_checked_against_the_name_not_the_address(monkeypatch):
    sent = []

    async def answer(self, request):
        sent.append(request)
        if request.url.host == "2001:db8::1":
            raise httpx.ConnectError("no route")
        return httpx.Response(200, text="ok")

    async def vet(url):
        return ["2001:db8::1", "93.184.216.34"]

    monkeypatch.setattr(polite_http, "polite_wait", _no_wait)
    monkeypatch.setattr(polite_http, "public_addresses", vet)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)

    response = await polite_get("https://example.com/a", public_only=True)

    assert response.url == "https://example.com/a"
    # The first address did not answer, so the host's second one was tried.
    assert [r.url.host for r in sent] == ["2001:db8::1", "93.184.216.34"]
    assert {r.headers["Host"] for r in sent} == {"example.com"}
    assert {r.extensions["sni_hostname"] for r in sent} == {"example.com"}


@pytest.mark.parametrize(
    "page",
    [
        # TechPowerUp, 2026-12-26: status 200, and the article's own title.
        "<title>A GPU Bracket | TechPowerUp</title><body><main>"
        '<h1 id="err-title">Automated bot check in progress</h1><p>This should only take a few'
        " seconds.</p></main>",
        "<html><head><title>Just a moment...</title></head></html>",
    ],
)
def test_a_bot_check_is_a_refusal_whatever_its_status(page):
    with pytest.raises(BotCheck) as refused:
        FetchResponse(200, page.encode(), page, httpx.Headers()).raise_for_status()
    assert refused.value.status_code == 403  # escalates and cools down like one


def test_an_article_about_bot_checks_is_an_article():
    page = "<h1>Why every site has an automated bot check in progress</h1><p>Just a moment...</p>"
    FetchResponse(200, page.encode(), page, httpx.Headers()).raise_for_status()


async def _no_wait(*args):
    return None


@pytest.mark.parametrize("module", ["page", "robots"])
async def test_a_link_from_a_feed_or_a_post_is_fetched_as_untrusted(module, monkeypatch):
    from episteme.ingest import page, robots

    asked = []

    async def fake_get(url, **kwargs):
        asked.append(kwargs.get("public_only"))
        return FetchResponse(200, b"", "", httpx.Headers(), url)

    monkeypatch.setattr({"page": page, "robots": robots}[module], "polite_get", fake_get)
    if module == "page":
        await page.extract_url("https://example.com/a", mode="polite")
    else:
        await robots.allowed("https://untrusted.example/a")
    assert asked == [True]


async def test_a_host_that_refuses_every_reader_is_never_asked_for_a_page(monkeypatch):
    """Phys.org answers its feed and refuses all its articles, so an item keeps the
    feed's text and neither the ingest, a Reddit link nor the research tool asks."""
    from episteme.ingest import page
    from episteme.research import tools

    asked = []

    async def fake_get(url, **kwargs):
        asked.append(url)
        return FetchResponse(200, b"", "", httpx.Headers(), url)

    monkeypatch.setattr(page, "polite_get", fake_get)
    monkeypatch.setattr(tools, "polite_get", fake_get)
    for url in ("https://phys.org/news/a.html", "https://WWW.Phys.org./news/a.html"):
        assert (await page.extract_url(url, mode="impersonate")).text is None
        with pytest.raises(tools.ResearchError, match="refuses automated readers"):
            await tools.fetch_page(url)
    assert asked == []

    other = "https://notphys.org/news/a.html"
    await page.extract_url(other, mode="polite")
    await tools.fetch_page(other)
    assert asked == [other, other]
