from datetime import UTC, datetime

from episteme.ingest.base import canonicalize_url, content_hash
from episteme.ingest.page import find_video_embeds
from episteme.ingest.rss import parse_feed

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Older discovery</title>
      <link>https://example.org/articles/old</link>
      <pubDate>Mon, 01 Jan 2024 10:00:00 GMT</pubDate>
      <description>An older item.</description>
    </item>
    <item>
      <title>New quantum result</title>
      <link>https://example.org/articles/quantum?utm_source=rss</link>
      <author>a.researcher@example.org</author>
      <pubDate>Wed, 01 Jan 2025 12:30:00 GMT</pubDate>
      <description>Something new about qubits.</description>
      <media:content url="https://example.org/img/quantum.jpg" medium="image"/>
    </item>
  </channel>
</rss>
"""


def test_parse_feed_maps_entries():
    items = parse_feed(SAMPLE_RSS)
    assert len(items) == 2
    newest = next(i for i in items if "quantum" in i.url)
    assert newest.title == "New quantum result"
    assert newest.published_at == datetime(2025, 1, 1, 12, 30, tzinfo=UTC)
    assert newest.summary == "Something new about qubits."
    assert newest.media_refs == [{"kind": "image", "url": "https://example.org/img/quantum.jpg"}]


def test_parse_feed_since_filter():
    since = datetime(2024, 6, 1, tzinfo=UTC)
    items = parse_feed(SAMPLE_RSS, since=since)
    assert [i.title for i in items] == ["New quantum result"]


def test_find_video_embeds_captures_players_not_links():
    """Embedded players (iframes) mean the article presents the video; mere links
    (sidebars, comments) must not become video candidates."""
    html = """
    <article>
      <iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ?rel=0"></iframe>
      <iframe src="https://player.vimeo.com/video/76979871"></iframe>
      <iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>
      <a href="https://www.youtube.com/watch?v=sidebar99">Related video</a>
    </article>
    """
    assert find_video_embeds(html) == [
        {"kind": "video", "url": "https://www.youtube.com/embed/dQw4w9WgXcQ"},
        {"kind": "video", "url": "https://player.vimeo.com/video/76979871"},
    ]


def test_find_video_embeds_respects_limit():
    html = " ".join(
        f'<iframe src="https://www.youtube.com/embed/video{i:03d}xx">' for i in range(9)
    )
    assert len(find_video_embeds(html, limit=3)) == 3


def test_canonicalize_url_strips_tracking_and_fragment():
    url = "HTTPS://Example.org/a/b?utm_source=rss&id=7&fbclid=x#section"
    assert canonicalize_url(url) == "https://example.org/a/b?id=7"


def test_content_hash_ignores_tracking_params():
    assert content_hash("https://example.org/a?utm_source=x") == content_hash(
        "https://example.org/a"
    )


def test_fetch_interval_gates_scheduled_ingest_only():
    """`fetch_interval_minutes` lets a touchy source (Phys.org) be polled less often
    than the global ingest cron; absent/zero keeps every-cron behavior."""
    from datetime import timedelta

    from episteme.models import Source
    from episteme.worker.tasks import _due_for_scheduled_fetch

    now = datetime.now(UTC)
    fresh = Source(
        config={"fetch_interval_minutes": 120}, last_fetched_at=now - timedelta(minutes=30)
    )
    due = Source(
        config={"fetch_interval_minutes": 120}, last_fetched_at=now - timedelta(minutes=121)
    )
    never_fetched = Source(config={"fetch_interval_minutes": 120}, last_fetched_at=None)
    no_interval = Source(config={}, last_fetched_at=now)

    assert not _due_for_scheduled_fetch(fresh, now)
    assert _due_for_scheduled_fetch(due, now)
    assert _due_for_scheduled_fetch(never_fetched, now)
    assert _due_for_scheduled_fetch(no_interval, now)


def test_a_new_source_keeps_only_the_cluster_window():
    """A source never fetched has no `last_fetched_at`; its first fetch used to
    keep the whole feed and fetch every page in it (0063)."""
    from datetime import UTC, datetime, timedelta

    from episteme.config import settings
    from episteme.models import Source
    from episteme.worker.tasks import _since

    fresh = Source(type_name="rss", name="S", config={})
    expected = datetime.now(UTC) - timedelta(days=settings.cluster_window_days)
    assert abs((_since(fresh) - expected).total_seconds()) < 5

    fetched = datetime(2026, 10, 1, tzinfo=UTC)
    seen = Source(type_name="rss", name="S", config={}, last_fetched_at=fetched)
    assert _since(seen) == fetched


def test_a_listing_yields_each_matching_article_once_in_page_order():
    from episteme.ingest.listing import parse_listing

    page = """<html><body>
      <a href="/newz/first-story">POPULARFirst story</a>
      <a href="/newz/second-story/"><img src="x.webp"></a>
      <a href="https://videocardz.com/newz/first-story">First storyOct 10</a>
      <a href="/newz/">all news</a>
      <a href="/about">About</a>
      <a href="https://example.org/newz/elsewhere">elsewhere</a>
    </body></html>"""
    items = parse_listing(
        page, "https://videocardz.com/", r"https://videocardz\.com/newz/[^/?#]+/?"
    )
    assert [item.url for item in items] == [
        "https://videocardz.com/newz/first-story",
        "https://videocardz.com/newz/second-story/",
    ]
    assert all(item.title is None and item.published_at is None for item in items)


def test_the_page_title_loses_the_site_name_and_nothing_else():
    from episteme.ingest.page import page_title

    assert page_title("RTX 5090 ends - VideoCardz.com", "VideoCardz.com") == "RTX 5090 ends"
    assert page_title("Ekot | Sveriges Radio", "Sveriges Radio") == "Ekot"
    assert page_title("A - B - C", "Other") == "A - B - C"
    assert page_title("Plain", None) == "Plain"


def test_the_page_date_is_the_published_time_with_its_offset():
    from datetime import UTC, datetime

    from episteme.ingest.page import page_published

    html = '<meta property="article:published_time" content="2026-10-10T07:21:07+00:00" />'
    assert page_published(html) == datetime(2026, 10, 10, 7, 21, 7, tzinfo=UTC)
    assert page_published("<html></html>") is None
    assert page_published('<meta property="article:published_time" content="soon">') is None


SVT_FOOTER = (
    "Så arbetar vi\n\nSVT:s nyheter ska stå för saklighet och opartiskhet. Det vi publicerar "
    "ska vara sant och relevant. Läs mer om hur vi arbetar.\n\nVal 2026\n\n"
    "- GuideRegeringsbildningen steg för stegSå ser vägen framåt ut"
)


def test_svt_text_ends_where_its_standards_blurb_begins():
    from episteme.ingest.page import strip_boilerplate

    body = "Polisen grep 15 personer.\n\nJO ska nu avgöra saken."
    url = "https://www.svt.se/nyheter/inrikes/x"
    for footer in (SVT_FOOTER, "# " + SVT_FOOTER, "## " + SVT_FOOTER):
        assert strip_boilerplate(url, f"{body}\n\n{footer}") == body
    assert strip_boilerplate("https://svt.se/nyheter/x", f"{body}\n\n{SVT_FOOTER}") == body
    verifierar = "Så arbetar vi på SVT Verifierar\n\nSVT Verifierar kombinerar journalistik."
    assert strip_boilerplate(url, f"{body}\n\n{verifierar}") == body


def test_the_cut_needs_the_whole_line_and_the_site():
    from episteme.ingest.page import strip_boilerplate

    inside = "Rektorn berättar: Så arbetar vi med tryggheten.\n\nMer text."
    assert strip_boilerplate("https://www.svt.se/x", inside) == inside
    other = f"Text.\n\n{SVT_FOOTER}"
    assert strip_boilerplate("https://www.dn.se/x", other) == other
    assert strip_boilerplate("https://notsvt.se/x", other) == other
    assert strip_boilerplate("https://www.svt.se/x", None) is None


async def test_an_svt_page_is_stored_without_its_footer(monkeypatch):
    import httpx

    from episteme.ingest import page
    from episteme.ingest.http import FetchResponse

    paragraphs = "".join(
        f"<p>Stycke {n} om händelsen, med tillräckligt mycket text för att räknas som brödtext.</p>"
        for n in range(1, 5)
    )
    html = (
        "<html><head><title>Rubrik | SVT Nyheter</title></head><body><article>"
        f"<h1>Rubrik</h1>{paragraphs}"
        "<h2>Så arbetar vi</h2><p>SVT:s nyheter ska stå för saklighet och opartiskhet. "
        "Det vi publicerar ska vara sant och relevant.</p>"
        "</article></body></html>"
    )

    async def fake_get(url, **kwargs):
        return FetchResponse(200, html.encode(), html, httpx.Headers({"Content-Type": "text/html"}))

    monkeypatch.setattr(page, "polite_get", fake_get)
    extracted = await page.extract_url("https://www.svt.se/nyheter/inrikes/x", mode="polite")
    assert "Stycke 4 om händelsen" in extracted.text
    assert "Så arbetar vi" not in extracted.text
    assert "saklighet" not in extracted.text


def test_the_pages_html_indentation_is_not_kept_as_markdown_code():
    """TechPowerUp, 2026-12-05: a tab before the headline made it a code block."""
    from episteme.ingest.page import unindent

    stored = "Saturday, December 5th 2026\n\n\t\n\t# A headline\n\n\t\t\t\t\t\tA paragraph."
    assert unindent(stored) == "Saturday, December 5th 2026\n\n\n# A headline\n\nA paragraph."


def test_a_fenced_block_keeps_its_indentation():
    from episteme.ingest.page import unindent

    code = "```\ndef f():\n    return 1\n```"
    assert unindent(f"\tIntro.\n\n{code}\n\n  After.") == f"Intro.\n\n{code}\n\nAfter."


def test_the_sky_and_telescope_listing_takes_articles_and_leaves_the_menu():
    """The links its news page carried on 2026-12-26: articles among section pages,
    page numbers, and old articles the site's menu points at."""
    from episteme.ingest.listing import parse_listing
    from episteme.seeds import SEED_LISTINGS

    config = dict(SEED_LISTINGS)["Sky & Telescope"]
    news = "https://skyandtelescope.org/astronomy-news/"
    articles = [
        "mars-odyssey-comes-to-an-end/",
        "did-astronomers-just-find-three-exomoons/",
        "observing-news/this-weeks-sky-at-a-glance-december-18-27-2/",
    ]
    menu = [
        "",
        "black-holes/",
        "spacecraft-and-space-missions/",
        "spacecraft-and-space-missions",
        "observing-news",
        "page/344/",
        "the-weakest-solar-cycle-in-100-years",
        "gravitational-wave-detection-heralds-new-era-of-science-0211201644/",
        "how-to-start-with-your-new-telescope/",
        "observing-news/is-betelgeuse-approaching-a-crossroads/",
        "black-holes/scientists-unveil-first-black-hole-image/",
    ]
    page = "".join(f'<a href="{news}{path}">x</a>' for path in menu + articles)
    items = parse_listing(page, config["list_url"], config["link_pattern"])
    assert [item.url for item in items] == [news + path for path in articles]


async def test_a_bot_check_never_becomes_an_articles_text(monkeypatch):
    """The item then keeps the text its feed gave, like any failed extraction."""
    import httpx
    import pytest

    from episteme.ingest import page
    from episteme.ingest.http import BotCheck, FetchResponse

    challenge = "<h1>Automated bot check in progress</h1><p>This should take a few seconds.</p>"

    async def fake_get(url, **kwargs):
        return FetchResponse(200, challenge.encode(), challenge, httpx.Headers(), url)

    monkeypatch.setattr(page, "polite_get", fake_get)
    with pytest.raises(BotCheck):
        await page.extract_url("https://www.techpowerup.com/1/a", mode="polite")
