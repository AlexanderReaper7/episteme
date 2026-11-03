"""The Reddit adapter (0065) and the robots.txt check for the pages it links to.

The listings are written by hand in Reddit's JSON layout: anonymous reads are
closed, so there was no real one to record without the reader's session.
"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from episteme.config import settings
from episteme.ingest import page, reddit, robots
from episteme.ingest.base import RawItem
from episteme.ingest.http import FetchResponse
from episteme.models import Source

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


def _post(**fields) -> dict:
    post = {
        "id": "abc123",
        "title": "A post",
        "author": "someone",
        "created_utc": (NOW - timedelta(hours=3)).timestamp(),
        "permalink": "/r/LocalLLaMA/comments/abc123/a_post/",
        "score": 100,
        "is_self": True,
        "selftext": "",
        "url": "https://www.reddit.com/r/LocalLLaMA/comments/abc123/a_post/",
    }
    post.update(fields)
    return {"kind": "t3", "data": post}


def _listing(*children) -> dict:
    return {"kind": "Listing", "data": {"children": list(children)}}


def _json(body) -> FetchResponse:
    import json

    text = json.dumps(body)
    return FetchResponse(
        200, text.encode(), text, httpx.Headers({"Content-Type": "application/json; charset=UTF-8"})
    )


def _source(**config) -> Source:
    return Source(
        type_name="reddit",
        name="r/LocalLLaMA",
        config={"subreddit": "LocalLLaMA", "http_mode": "impersonate", **config},
    )


@pytest.fixture
def cookie(monkeypatch):
    monkeypatch.setattr(settings, "reddit_cookie", "reddit_session=secret")
    monkeypatch.setattr(settings, "reddit_base_url", "https://old.reddit.com")


@pytest.fixture(autouse=True)
def _fresh_robots_cache():
    robots._cache.clear()
    yield
    robots._cache.clear()


# --- the listing ---------------------------------------------------------------


def test_a_post_is_stored_at_its_www_permalink_whichever_host_read_it():
    items = reddit.parse_listing(_listing(_post(selftext="Body text.", author="alice")), {}, NOW)
    assert [i.url for i in items] == ["https://www.reddit.com/r/LocalLLaMA/comments/abc123/a_post/"]
    assert items[0].author == "u/alice"
    assert items[0].summary == "Body text."
    assert items[0].published_at == NOW - timedelta(hours=3)


def test_the_listing_filters_drop_each_excluded_post_and_keep_the_rest():
    old = (NOW - timedelta(days=settings.cluster_window_days + 1)).timestamp()
    children = [
        _post(permalink="/r/x/comments/keep/k/"),
        _post(permalink="/r/x/comments/sticky/s/", stickied=True),
        _post(permalink="/r/x/comments/nsfw/n/", over_18=True),
        _post(permalink="/r/x/comments/low/l/", score=4),
        _post(permalink="/r/x/comments/meme/m/", link_flair_text="Funny "),
        _post(permalink="/r/x/comments/old/o/", created_utc=old),
        _post(permalink="/r/x/comments/gone/g/", removed_by_category="moderator"),
        _post(permalink="/r/x/comments/removed/r/", selftext="[removed]"),
        {"kind": "t1", "data": {"permalink": "/r/x/comments/comment/c/"}},
    ]
    config = {"min_score": 5, "exclude_flairs": ["funny"]}
    kept = reddit.parse_listing(_listing(*children), config, NOW)
    assert [i.url.split("/")[6] for i in kept] == ["keep"]


def test_nsfw_is_kept_only_when_the_source_asks_for_it():
    listing = _listing(_post(over_18=True))
    assert reddit.parse_listing(listing, {"include_nsfw": True}, NOW)
    assert not reddit.parse_listing(listing, {}, NOW)


def test_a_link_post_links_to_its_page_and_a_media_post_to_nothing():
    article = _post(
        is_self=False,
        url="https://example.org/news/1",
        url_overridden_by_dest="https://example.org/news/1",
    )
    image = _post(
        is_self=False,
        url="https://i.redd.it/x.jpg",
        url_overridden_by_dest="https://i.redd.it/x.jpg",
    )
    gif = _post(is_self=False, url="https://i.imgur.com/y.gifv")
    video = _post(is_self=False, url="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    other_thread = _post(is_self=False, url="https://www.reddit.com/r/y/comments/zz/t/")
    assert reddit.linked_page(article["data"]) == "https://example.org/news/1"
    for post in (image, gif, video, other_thread, _post()):
        assert reddit.linked_page(post["data"]) is None


def test_a_crosspost_shows_its_parents_content_under_its_own_permalink():
    crosspost = _post(
        permalink="/r/LocalLLaMA/comments/xp1/crossposted/",
        is_self=False,
        selftext="",
        url="/r/other/comments/orig/original/",
        crosspost_parent_list=[
            {"is_self": False, "selftext": "", "url": "https://example.org/paper"}
        ],
    )
    [item] = reddit.parse_listing(_listing(crosspost), {}, NOW)
    assert item.url.endswith("/comments/xp1/crossposted/")
    assert item.links_to == "https://example.org/paper"


def test_media_is_the_gallery_in_order_else_the_preview_plus_a_youtube_embed():
    gallery = {
        "is_gallery": True,
        "gallery_data": {"items": [{"media_id": "b"}, {"media_id": "a"}, {"media_id": "bad"}]},
        "media_metadata": {
            "a": {"status": "valid", "s": {"u": "https://preview.redd.it/a.jpg?s=1"}},
            "b": {"status": "valid", "s": {"u": "https://preview.redd.it/b.jpg?s=2"}},
            "bad": {"status": "failed"},
        },
        "preview": {"images": [{"source": {"url": "https://preview.redd.it/p.jpg"}}]},
    }
    assert [r["url"] for r in reddit.post_media(gallery)] == [
        "https://preview.redd.it/b.jpg?s=2",
        "https://preview.redd.it/a.jpg?s=1",
    ]
    youtube = {
        "url": "https://youtu.be/dQw4w9WgXcQ",
        "preview": {"images": [{"source": {"url": "https://i.ytimg.com/vi/x/hq.jpg"}}]},
    }
    assert reddit.post_media(youtube) == [
        {"kind": "image", "url": "https://i.ytimg.com/vi/x/hq.jpg"},
        {"kind": "video", "url": "https://www.youtube.com/embed/dQw4w9WgXcQ"},
    ]


# --- the comments and the stored text -----------------------------------------


def _comments(*bodies) -> list:
    children = []
    for i, (author, body, extra) in enumerate(bodies):
        children.append(
            {"kind": "t1", "data": {"author": author, "body": body, "score": 100 - i, **extra}}
        )
    children.append({"kind": "more", "data": {"children": ["x"]}})
    return [
        _listing(_post(score=1234, num_comments=321)),
        {"kind": "Listing", "data": {"children": children}},
    ]


def test_comments_skip_moderators_bots_and_the_deleted_and_stop_at_the_limit():
    data = _comments(
        ("mod", "Read the rules.", {"stickied": True, "distinguished": "moderator"}),
        ("AutoModerator", "I am a bot.", {}),
        ("a", "First real one.", {}),
        ("[deleted]", "[deleted]", {}),
        ("b", "[removed]", {}),
        ("c", "Second real one.", {}),
        ("d", "Third, over the limit.", {}),
    )
    assert [c["author"] for c in reddit.parse_comments(data, 2)] == ["a", "c"]


def test_the_stored_text_names_the_comments_as_reddit_users_and_quotes_them():
    text = reddit.compose_text(
        subreddit="LocalLLaMA",
        self_text=None,
        page_text="The article body.",
        page_url="https://example.org/news/1",
        comments=[{"author": "a", "score": 1500, "body": "Line one.\n\nLine two."}],
        score=1234,
        num_comments=321,
    )
    assert text == (
        "## The linked page, example.org\n\nThe article body.\n\n"
        "## Top comments from Reddit users on r/LocalLLaMA (1,234 points, 321 comments)\n\n"
        "**u/a**, 1,500 points\n\n> Line one.\n>\n> Line two."
    )


def test_a_post_with_nothing_to_say_stores_no_text():
    assert (
        reddit.compose_text(
            subreddit="x", self_text="[deleted]", page_text=None, page_url=None, comments=[]
        )
        is None
    )


# --- the session --------------------------------------------------------------


async def test_without_a_cookie_nothing_is_fetched(monkeypatch):
    monkeypatch.setattr(settings, "reddit_cookie", "")

    async def must_not_run(*args, **kwargs):
        raise AssertionError("fetched without a session")

    monkeypatch.setattr(reddit, "polite_get", must_not_run)
    with pytest.raises(reddit.RedditLoginRequired):
        await reddit.RedditAdapter().fetch(_source(), None)


async def test_a_login_redirect_fails_the_fetch_instead_of_reading_as_no_posts(monkeypatch, cookie):
    calls = []

    async def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return FetchResponse(
            302, b"", "", httpx.Headers({"Location": "https://old.reddit.com/login/?reason=lor2"})
        )

    monkeypatch.setattr(reddit, "polite_get", fake_get)
    with pytest.raises(reddit.RedditLoginRequired):
        await reddit.RedditAdapter().fetch(_source(), None)
    [(url, kwargs)] = calls
    assert url == "https://old.reddit.com/r/LocalLLaMA/top.json?limit=25&raw_json=1&t=day"
    assert kwargs["follow_redirects"] is False
    assert kwargs["extra_headers"] == {"Cookie": "reddit_session=secret"}


async def test_an_html_answer_is_a_login_wall_not_an_empty_listing(monkeypatch, cookie):
    async def fake_get(url, **kwargs):
        html = "<html><title>Welcome to Reddit</title></html>"
        return FetchResponse(200, html.encode(), html, httpx.Headers({"Content-Type": "text/html"}))

    monkeypatch.setattr(reddit, "polite_get", fake_get)
    with pytest.raises(reddit.RedditLoginRequired):
        await reddit.RedditAdapter().fetch(_source(), None)


async def test_a_browser_mode_source_still_reads_reddit_without_a_browser(monkeypatch, cookie):
    modes = []

    async def fake_get(url, **kwargs):
        modes.append(kwargs["mode"])
        return _json(_listing())

    monkeypatch.setattr(reddit, "polite_get", fake_get)
    await reddit.RedditAdapter().fetch(_source(http_mode="browser"), None)
    assert modes == ["impersonate"]


async def test_the_cookie_goes_to_reddit_and_never_to_the_linked_page(monkeypatch, cookie):
    reddit_calls, page_calls = [], []

    async def reddit_get(url, **kwargs):
        reddit_calls.append(url)
        return _json(_comments(("a", "A correction.", {})))

    async def page_get(url, **kwargs):
        page_calls.append((url, kwargs))
        if url.endswith("/robots.txt"):
            return FetchResponse(404, b"", "", httpx.Headers())
        html = "<html><body><article><p>The article body, long enough to keep.</p></article></body></html>"
        return FetchResponse(200, html.encode(), html, httpx.Headers({"Content-Type": "text/html"}))

    monkeypatch.setattr(reddit, "polite_get", reddit_get)
    monkeypatch.setattr(page, "polite_get", page_get)
    monkeypatch.setattr(robots, "polite_get", page_get)
    item = RawItem(
        url="https://www.reddit.com/r/LocalLLaMA/comments/abc123/a_post/",
        links_to="https://example.org/news/1",
    )
    extracted = await reddit.RedditAdapter().extract(item, _source())
    assert reddit_calls == [
        "https://old.reddit.com/comments/abc123.json?sort=top&limit=8&depth=1&raw_json=1"
    ]
    assert [url for url, _ in page_calls] == [
        "https://example.org/robots.txt",
        "https://example.org/news/1",
    ]
    for _, kwargs in page_calls:
        assert "Cookie" not in (kwargs.get("extra_headers") or {})
        assert kwargs.get("mode", "polite") == "polite"
    assert "A correction." in extracted.text
    assert "## The linked page, example.org" in extracted.text


async def test_a_page_robots_txt_disallows_is_never_fetched(monkeypatch, cookie):
    fetched = []

    async def page_get(url, **kwargs):
        fetched.append(url)
        if url.endswith("/robots.txt"):
            body = "User-agent: *\nDisallow: /news/*\n"
            return FetchResponse(200, body.encode(), body, httpx.Headers())
        raise AssertionError(f"fetched a disallowed page: {url}")

    async def reddit_get(url, **kwargs):
        return _json(_comments())

    monkeypatch.setattr(reddit, "polite_get", reddit_get)
    monkeypatch.setattr(page, "polite_get", page_get)
    monkeypatch.setattr(robots, "polite_get", page_get)
    item = RawItem(
        url="https://www.reddit.com/r/LocalLLaMA/comments/abc123/a_post/",
        summary="The poster's own words.",
        links_to="https://example.org/news/1",
    )
    extracted = await reddit.RedditAdapter().extract(item, _source())
    assert fetched == ["https://example.org/robots.txt"]
    assert extracted.text == "The poster's own words."


# --- robots.txt ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "body", "url", "expected"),
    [
        (404, "", "https://a.example/anything", True),
        (503, "", "https://a.example/anything", False),
        (200, "User-agent: *\nDisallow: /private/\n", "https://a.example/private/x", False),
        (200, "User-agent: *\nDisallow: /private/\n", "https://a.example/public/x", True),
        (200, "User-agent: *\nDisallow: /*?print=\n", "https://a.example/a?print=1", False),
        (200, "User-agent: GPTBot\nDisallow: /\n", "https://a.example/a", True),
        (200, "User-agent: Episteme\nDisallow: /\n", "https://a.example/a", False),
    ],
)
async def test_robots_txt_reads_like_rfc_9309(monkeypatch, status, body, url, expected):
    async def fake_get(url, **kwargs):
        return FetchResponse(status, body.encode(), body, httpx.Headers())

    monkeypatch.setattr(robots, "polite_get", fake_get)
    assert await robots.allowed(url) is expected


async def test_an_unreachable_robots_txt_disallows(monkeypatch):
    async def fake_get(url, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(robots, "polite_get", fake_get)
    assert await robots.allowed("https://a.example/x") is False


async def test_a_hosts_robots_txt_is_read_once_per_cache_window(monkeypatch):
    reads = []

    async def fake_get(url, **kwargs):
        reads.append(url)
        return FetchResponse(404, b"", "", httpx.Headers())

    monkeypatch.setattr(robots, "polite_get", fake_get)
    for path in ("/a", "/b", "/c"):
        await robots.allowed(f"https://A.example{path}")
    assert reads == ["https://a.example/robots.txt"]


# --- adding a subreddit -------------------------------------------------------


@pytest.mark.parametrize(
    ("subreddit", "language"),
    [("not a name", None), ("x", None), ("a" * 22, None), ("LocalLLaMA", "de")],
)
async def test_adding_a_subreddit_refuses_what_is_not_one_before_touching_the_database(
    subreddit, language
):
    from fastapi import HTTPException

    from episteme.web.api import api_add_subreddit

    with pytest.raises(HTTPException) as caught:
        await api_add_subreddit(subreddit, language)
    assert caught.value.status_code == 422
