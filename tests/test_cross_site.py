"""A page on another site cannot write through the reader's browser (0070)."""

import pytest
from fastapi.testclient import TestClient

from episteme.web.app import app

# Its limit is refused before the handler runs, so 422 means the request got in.
WRITE = "/api/jobs/defer/write?limit=0"

BROWSER_WRITES = {
    "our own page": ({"Sec-Fetch-Site": "same-origin"}, True),
    "typed or bookmarked": ({"Sec-Fetch-Site": "none"}, True),
    "another site": ({"Sec-Fetch-Site": "cross-site"}, False),
    "another port or tailnet service": ({"Sec-Fetch-Site": "same-site"}, False),
    "older browser, our own page": ({"Origin": "http://testserver"}, True),
    "older browser, another site": ({"Origin": "https://evil.example"}, False),
    "a sandboxed frame": ({"Origin": "null"}, False),
    "the newer header wins": (
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://proxy.example"},
        True,
    ),
    "the app, the warden, curl": ({}, True),
}


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(("headers", "allowed"), BROWSER_WRITES.values(), ids=BROWSER_WRITES)
def test_a_write_is_judged_by_where_the_browser_says_it_came_from(client, headers, allowed):
    response = client.post(WRITE, headers=headers)
    assert response.status_code == (422 if allowed else 403)


def test_every_write_route_is_covered(client):
    """The assistant's approval is the one that matters most (0036), so the claim is
    about the whole app and not a list someone has to keep."""
    foreign = {"Sec-Fetch-Site": "cross-site"}
    writes = [
        (method, path)
        for path, methods in app.openapi()["paths"].items()
        for method in set(methods) - {"get", "head", "options"}
    ]
    assert ("post", "/chat/proposal/{proposal_id}/resolve") in writes
    for method, path in writes:
        assert client.request(method, path, headers=foreign).status_code == 403, path


def test_a_link_from_another_site_still_opens(client):
    response = client.get("/static/style.css", headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 200
