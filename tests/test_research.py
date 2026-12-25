"""Research tools: transport-error containment, the final URL, and outbound-link
extraction. The address check itself is `polite_get`'s (`test_http.py`)."""

import httpx
import pytest

import episteme.research.tools as tools
from episteme.ingest.http import FetchResponse
from episteme.research.tools import ResearchError, _extract_links


async def test_fetch_page_reports_final_post_redirect_url(monkeypatch):
    """A requested URL can redirect to a different page entirely (the post-29 case:
    a bad article ID redirected an LHC-slugged URL to an unrelated article). The
    result must attribute the content to the URL that actually served it."""
    html = '<html><title>Other Topic</title><a href="/next">More</a></html>'
    seen = {}

    async def fake_get(url, **kwargs):
        seen.update(kwargs)
        return FetchResponse(
            200, html.encode(), html, httpx.Headers(), "https://example.com/actual"
        )

    monkeypatch.setattr(tools, "polite_get", fake_get)

    page = await tools.fetch_page("https://example.com/requested")
    assert page["url"] == "https://example.com/actual"
    assert page["title"] == "Other Topic"
    assert page["links"] == [{"url": "https://example.com/next", "text": "More"}]
    assert seen == {"public_only": True}  # the URL is the model's, so never trusted


@pytest.mark.parametrize("url", ["http://127.0.0.1/x", "file:///etc/passwd", "http://[::1/"])
async def test_fetch_page_reports_a_refused_address_as_a_tool_error(url):
    with pytest.raises(ResearchError):
        await tools.fetch_page(url)


async def test_fetch_page_transport_error_becomes_research_error(monkeypatch):
    """A dead host must surface as a tool error the model can react to, not an
    exception that aborts the whole research loop (httpx errors are not OSError)."""

    async def boom(url, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(tools, "polite_get", boom)
    with pytest.raises(ResearchError, match="fetch failed"):
        await tools.fetch_page("http://8.8.8.8/x")


async def test_web_search_encodes_query(monkeypatch):
    seen = {}

    async def fake_get(url, **kwargs):
        seen["url"] = url
        return FetchResponse(200, b"", '{"results": []}', httpx.Headers())

    monkeypatch.setattr(tools, "polite_get", fake_get)

    assert await tools.web_search("black holes & M87 #EHT") == []
    assert "q=black+holes+%26+M87+%23EHT" in seen["url"]
    assert "format=json" in seen["url"]


async def test_web_search_transport_error_becomes_research_error(monkeypatch):
    async def boom(url, **kwargs):
        raise httpx.ReadTimeout("searxng down")

    monkeypatch.setattr(tools, "polite_get", boom)
    with pytest.raises(ResearchError, match="search failed"):
        await tools.web_search("anything")


def test_extract_links_keeps_outbound_anchor_text():
    """The JWST case: a 'Read more' anchor to a richer external page must survive,
    with its text, even though trafilatura's content extraction drops it."""
    html = (
        "<html><body>"
        '<a href="https://esawebb.org/images/potm2606a/">Read more about the image.</a>'
        '<a href="/relative/path">A relative link</a>'
        '<a href="mailto:someone@example.org">email</a>'
        '<a href="javascript:void(0)">js</a>'
        "</body></html>"
    )
    links = _extract_links(html, "https://www.nasa.gov/image-article/young-galaxy-cluster/")
    urls = {link["url"]: link["text"] for link in links}

    assert urls["https://esawebb.org/images/potm2606a/"] == "Read more about the image."
    # relative resolved against the base host
    assert "https://www.nasa.gov/relative/path" in urls
    # non-http schemes dropped
    assert not any(u.startswith(("mailto:", "javascript:")) for u in urls)


def test_extract_links_deduplicates():
    html = (
        '<a href="https://x.org/a">one</a>'
        '<a href="https://x.org/a">one again</a>'
        '<a href="https://x.org/b">two</a>'
    )
    links = _extract_links(html, "https://x.org/")
    assert [link["url"] for link in links] == ["https://x.org/a", "https://x.org/b"]
