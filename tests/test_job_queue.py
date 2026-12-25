"""The web process opens the job queue's pool once, at startup."""

import time
from pathlib import Path

import pytest
from procrastinate.exceptions import AppNotOpen

import episteme
import episteme.web.app as web
from episteme.config import settings
from episteme.worker.app import app as job_app


async def test_the_web_starts_with_the_queue_open_even_when_the_database_is_down(monkeypatch):
    monkeypatch.setattr(job_app.connector, "_async_pool", None)
    monkeypatch.setattr(job_app.connector, "_pool_externally_set", False)
    monkeypatch.setattr(settings, "database_url", "postgresql://nobody@127.0.0.1:1/none")
    with pytest.raises(AppNotOpen):
        job_app.connector.pool  # noqa: B018 - the property is what raises

    start = time.monotonic()
    async with web.app.router.lifespan_context(web.app):
        pool = job_app.connector.pool
        assert not pool.closed
        assert time.monotonic() - start < 5  # did not wait for a connection
    assert pool.closed


def test_nothing_opens_the_queue_for_one_request():
    """Opening is also closing: whoever leaves the block first closes the pool that
    every other request is using. `bootstrap` runs alone, before either process."""
    root = Path(episteme.__file__).parent
    openers = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if ".open_async(" in path.read_text()
    }
    assert openers == {"bootstrap.py", "web/app.py"}
