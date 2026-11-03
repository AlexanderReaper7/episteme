"""What the feed shows of the check and the categories (0066): the section bar,
a section's stream, the verdict line on a card and on a post page, and the
reader's rules on /tune."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from episteme.models import Story
from episteme.recommend.profile import ProfileState
from episteme.web import app as web_app
from episteme.web import cards
from episteme.web.templating import templates


def _sql(clause) -> str:
    return str(
        select(Story.id)
        .where(clause)
        .compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


# --- a section's stream ----------------------------------------------------------


def test_a_section_holds_its_own_stories_and_every_sub_sections():
    sql = _sql(web_app._category_filter("technology"))
    assert "stories.category = 'technology'" in sql
    assert "stories.category LIKE 'technology/%%'" in sql


def test_a_sub_section_holds_only_its_own():
    sql = _sql(web_app._category_filter("technology/ai"))
    assert "stories.category = 'technology/ai'" in sql
    assert "LIKE" not in sql


@pytest.mark.parametrize("bad", ["tech", "technology/quantum", "health/ai", "../admin"])
def test_a_slug_that_is_not_a_leaf_is_a_404(bad):
    with pytest.raises(HTTPException) as raised:
        web_app._valid_category(bad)
    assert raised.value.status_code == 404


def test_no_slug_is_the_whole_feed():
    assert web_app._valid_category(None) is None
    assert web_app._valid_category("") is None


def test_the_bar_lights_the_section_and_marks_the_page_it_is():
    nav = web_app._category_nav("technology/ai")
    tech = next(s for s in nav["sections"] if s["label"] == "Technology")
    assert tech["active"] and not tech["current"]
    ai = next(s for s in nav["subs"] if s["label"] == "AI")
    assert ai["active"] and ai["current"]
    assert nav["subs"][0] == {
        "label": "All Technology",
        "href": "/category/technology",
        "active": False,
        "current": False,
    }
    assert not nav["all_active"]


def test_a_section_without_sub_sections_has_no_second_row():
    assert web_app._category_nav("health")["subs"] == []
    assert web_app._category_nav(None)["all_active"]


# --- the card ----------------------------------------------------------------------


def _post(kind="aggregate", **story_fields):
    source = SimpleNamespace(name="Ars", type_name="rss")
    item = SimpleNamespace(
        title="A chip ships", url="https://ars.example/1", source=source, media_refs=None
    )
    story = SimpleNamespace(
        items=[item],
        topics=[],
        last_item_at=datetime(2026, 11, 3, 8, 0),
        category="technology/hardware",
        check_verdict="corroborated",
        check_note="Intel's own release confirms the date.",
        check_evidence=[{"title": "Release", "url": "https://intel.example/r", "outlet": "intel"}],
    )
    story.__dict__.update(story_fields)
    return SimpleNamespace(
        id=42,
        kind=kind,
        title="A title",
        summary="A summary.",
        story=story,
        href=None,
        topics=[],
        banner_url=None,
        generated_at=datetime(2026, 11, 3, 8, 0),
        publish_at=None,
        reading_time_minutes=5,
        difficulty="intermediate",
    )


def _render(post, category=None) -> str:
    return templates.env.get_template("_feed.html").render(
        cards=cards.build_page([post], {}),
        feedback_contexts={
            42: {
                "post_id": 42,
                "signals": {},
                "topic_signals": {},
                "source_signals": {},
                "post_topics": [],
                "post_sources": [],
                "variant": "card",
            }
        },
        has_more=True,
        next_cursor={"at": "1.5", "id": 42},
        first_page=True,
        category=category,
    )


@pytest.mark.parametrize("kind", ["aggregate", "article"])
def test_a_checked_card_wears_its_verdict_and_its_section(kind):
    html = _render(_post(kind))
    assert 'class="card-check card-check--corroborated"' in html
    assert "Corroborated" in html and "Intel&#39;s own release confirms the date." in html
    assert '<a class="card-category" href="/category/technology/hardware">' in html
    assert "Technology › Hardware" in html


def test_a_story_published_before_the_check_wears_no_verdict():
    assert "card-check" not in _render(_post(check_verdict="predates"))


def test_a_filed_post_wears_no_verdict_even_if_its_story_had_one():
    assert cards.build(_post("filed"), {}).check is None


def test_the_verdict_and_category_are_in_the_card_json_and_so_in_the_validator():
    data = cards.as_json(cards.build(_post(), {}))
    assert data["check"]["verdict"] == "corroborated"
    assert data["check"]["evidence"][0]["url"] == "https://intel.example/r"
    assert data["category"] == "technology/hardware"
    page = {"cards": [cards.build(_post(), {})], "has_more": False, "next_cursor": None}
    disputed = {**page, "cards": [cards.build(_post(check_verdict="disputed"), {})]}
    assert web_app._feed_partial_etag(page) != web_app._feed_partial_etag(disputed)


def test_a_sections_next_page_stays_in_the_section():
    html = _render(_post(), category="technology/ai")
    assert "&category=technology/ai" in html or "&category=technology%2Fai" in html


def test_an_empty_section_says_so():
    html = templates.env.get_template("_feed.html").render(
        cards=[],
        feedback_contexts={},
        has_more=False,
        next_cursor=None,
        first_page=True,
        category="health",
        category_label="Health",
    )
    assert "Nothing filed under Health yet." in html


# --- the post page ----------------------------------------------------------------


def test_the_post_page_shows_the_whole_note_and_its_evidence():
    post = _post("article")
    check = cards.check_of(post.kind, post.story)
    html = templates.env.get_template("post.html").render(
        post=SimpleNamespace(
            id=42,
            kind="article",
            topics=[],
            generated_at=datetime(2026, 11, 3),
            reading_time_minutes=5,
            difficulty="intermediate",
            model_used="m",
        ),
        title="A title",
        sections=[],
        inlined=False,
        outlets=[],
        check=check,
        category="technology/hardware",
        category_label="Technology › Hardware",
        fb={
            "post_id": 42,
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
    assert 'class="post-check post-check--corroborated"' in html
    assert 'href="https://intel.example/r" target="_blank"' in html


# --- the reader's rules on /tune -------------------------------------------------


def _tune(**overrides):
    context = {
        "profile": ProfileState(),
        "events": [],
        "posts": {},
        "sources": {},
        "topic_rows": [],
        "topic_labels": {},
        "vocabulary": [],
        "blockable_sources": [],
        "clamp": 6.0,
        "saved": 0,
        "rules": [],
        "max_rule_chars": 300,
    }
    context.update(overrides)
    return templates.env.get_template("_tune_panel.html").render(**context)


def test_each_rule_shows_what_it_has_dropped_and_its_switch():
    html = _tune(
        rules=[
            {"id": 3, "text": "No ads.", "enabled": True, "dropped": 12},
            {"id": 5, "text": "No gossip.", "enabled": False, "dropped": 0},
        ]
    )
    assert 'value="No ads."' in html and "12 dropped" in html
    assert 'hx-post="/tune/rules/3/enabled?value=false"' in html
    assert 'hx-post="/tune/rules/5/enabled?value=true"' in html
    assert 'class="rule-row is-off"' in html
    # Deleting is confirmed; switching off is the gentle way out and says so.
    assert 'hx-post="/tune/rules/3/delete"' in html and "hx-confirm=" in html


def test_no_rules_says_what_judges_stories_instead():
    assert "No rules." in _tune()


def test_a_refused_rule_is_shown_in_place():
    html = _tune(rule_error="Write the rule first")
    assert 'role="alert">Write the rule first' in html
