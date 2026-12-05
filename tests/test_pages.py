"""An aggregate is read inside Episteme (0066): its page is its story's items."""

from datetime import UTC, datetime
from types import SimpleNamespace

from episteme.models import Post
from episteme.web import pages
from episteme.web.templating import templates


def _item(id, outlet, title, text, media=(), raw=None):
    return SimpleNamespace(
        id=id,
        title=title,
        url=f"https://{outlet.lower()}.example/{id}",
        source=SimpleNamespace(name=outlet),
        extracted_text=text,
        raw_content=raw,
        media_refs=list(media),
    )


PRIMARY = _item(
    1,
    "Ars",
    "A chip ships",
    "# A chip ships\n\nThe first paragraph.\n\nThe second.",
    media=[
        {"kind": "image", "url": "https://img.example/lead.jpg"},
        {"kind": "video", "url": "https://www.youtube.com/embed/abc123def"},
    ],
)
SECOND = _item(
    2,
    "Phoronix",
    "Benchmarks",
    "Numbers here.",
    media=[{"kind": "image", "url": "https://img.example/2.jpg"}],
)


def test_the_page_leads_with_one_picture_then_the_primary_text_then_each_outlet():
    sections = pages.inline_sections([PRIMARY, SECOND])
    assert [s["type"] for s in sections] == ["image", "prose", "prose", "video", "sources"]
    image, lead, other, video, sources = sections
    assert image["url"] == "https://img.example/lead.jpg"
    assert image["attribution"] == "Ars" and image["source_url"] == PRIMARY.url
    # The page prints the title once; the extractor's own copy of it goes.
    assert lead["text"] == "The first paragraph.\n\nThe second."
    assert other["text"] == "## Phoronix: Benchmarks\n\nNumbers here."
    assert video["url"] == "https://www.youtube.com/embed/abc123def"
    assert sources["items"] == [
        {"title": "A chip ships", "url": PRIMARY.url, "outlet": "Ars"},
        {"title": "Benchmarks", "url": SECOND.url, "outlet": "Phoronix"},
    ]


def test_a_heading_that_is_not_the_title_stays():
    item = _item(1, "Ars", "A chip ships", "# Background\n\nText.")
    assert pages.inline_sections([item])[0]["text"] == "# Background\n\nText."


def test_an_item_with_no_text_still_names_its_outlet_and_cites_it():
    sections = pages.inline_sections([PRIMARY, _item(3, "LWN", "Brief", None)])
    assert {"type": "prose", "text": "## LWN: Brief"} in sections
    assert sections[-1]["items"][-1]["outlet"] == "LWN"


def test_a_feed_summary_longer_than_the_extraction_is_what_the_page_shows():
    item = _item(1, "Ekot", "Rubrik", "Rubrik", raw="<p>Tre hela meningar om saken.</p>")
    assert pages.inline_sections([item])[0]["text"] == "Tre hela meningar om saken."


def test_a_feed_summary_is_shown_with_its_entities_decoded():
    """Seen on the app 2026-11-03: Ekot's summary ended in a literal `&nbsp;`."""
    raw = "<p>Lågorna spreds fort.&nbsp;</p><p>Bolaget &amp; staten &#8217;svarar&#8217;.</p>"
    item = _item(1, "Ekot", "Rubrik", "Rubrik", raw=raw)
    text = pages.inline_sections([item])[0]["text"]
    assert "&" not in text.replace("Bolaget & staten", "")
    assert "Bolaget & staten ’svarar’." in text


def test_an_aggregate_takes_its_title_from_the_primary_item_and_an_article_its_own():
    aggregate = Post(kind="aggregate", sections=None)
    article = Post(kind="article", title="Own title", sections=[{"type": "prose", "text": "x"}])
    assert pages.title(aggregate, [PRIMARY, SECOND]) == "A chip ships"
    assert pages.title(article, [PRIMARY]) == "Own title"
    assert pages.sections(article, [PRIMARY]) == [{"type": "prose", "text": "x"}]
    assert pages.sections(aggregate, []) == []


def test_the_inlined_page_names_the_outlets_and_claims_no_writer():
    post = Post(
        id=7,
        kind="aggregate",
        topics=["hardware"],
        generated_at=datetime(2026, 11, 3, tzinfo=UTC),
    )
    items = [PRIMARY, SECOND]
    html = templates.env.get_template("post.html").render(
        post=post,
        title=pages.title(post, items),
        sections=pages.sections(post, items),
        inlined=True,
        outlets=["Ars", "Phoronix"],
        fb={
            "post_id": 7,
            "signals": {},
            "topic_signals": {},
            "source_signals": {},
            "post_topics": [],
            "post_sources": [],
            "variant": "page",
        },
        voices=[],
        tts_configured=False,
    )
    assert "<h1>A chip ships</h1>" in html
    assert "Ars · Phoronix" in html
    assert "<p>The first paragraph.</p>" in html
    assert "Numbers here." in html
    assert "Written by" not in html
    assert "min ·" not in html


def test_the_headline_goes_from_under_its_kicker_and_the_kicker_stays():
    """TechPowerUp's text opens with a dateline, then the headline."""
    text = "Saturday, December 5th 2026\n\n\n# PC Shipments Fall\n\nIt is well documented."
    item = _item(1, "TechPowerUp", "PC Shipments Fall", text)
    lead = pages.inline_sections([item])[0]["text"]
    assert lead == "Saturday, December 5th 2026\n\nIt is well documented."


def test_a_headline_as_a_plain_line_goes_too():
    item = _item(1, "Phoronix", "Mesa 26 Released", "Mesa 26 Released\n\nThe release notes.")
    assert pages.inline_sections([item])[0]["text"] == "The release notes."


def test_a_title_line_under_a_paragraph_stays():
    """Archaeology Magazine opens with a paragraph, and the title line follows it."""
    text = "GABORONE, BOTSWANA—Close to 100 hand axes have been found.\n\nHand Axes\n\nMore."
    item = _item(1, "Archaeology", "Hand Axes", text)
    assert pages.inline_sections([item])[0]["text"] == text
