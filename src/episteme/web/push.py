"""The Android app's UnifiedPush registrations (0064).

The app's distributor hands it an endpoint and the connector a key pair; the app
posts both here and `notify.publish` pushes to every row. Single-user and on the
tailnet, so there is no auth, the same as every other route.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert

from .. import notify
from ..db import SessionLocal
from ..models import PushEndpoint

router = APIRouter(prefix="/api/push")


class Registration(BaseModel):
    """What the connector's `PushEndpoint` carries, as the app sends it."""

    url: str
    p256dh: str
    auth: str


def check(registration: Registration) -> None:
    """Refuse a registration nothing could ever be delivered to, with a 422.

    Checked here rather than at the first push: a bad key found at 06:00 is one
    warning in a log, and the phone it belongs to never learns it is deaf.
    """
    parts = urlsplit(registration.url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise HTTPException(422, "url must be an absolute http(s) URL")
    try:
        notify.receiver_key(registration.p256dh)
    except ValueError as exc:
        raise HTTPException(422, f"p256dh: {exc}") from None
    try:
        auth = notify._b64(registration.auth)
    except ValueError:
        auth = b""
    if len(auth) != 16:
        raise HTTPException(422, "auth must be 16 bytes, base64url")


@router.post("/endpoints", status_code=204)
async def register(registration: Registration) -> Response:
    """Add or refresh one device. The connector hands out new keys with a new
    endpoint and may re-send an old one, so the URL is the identity and a repeat
    replaces the keys."""
    check(registration)
    statement = insert(PushEndpoint).values(
        url=registration.url, p256dh=registration.p256dh, auth=registration.auth
    )
    statement = statement.on_conflict_do_update(
        index_elements=[PushEndpoint.url],
        set_={
            "p256dh": statement.excluded.p256dh,
            "auth": statement.excluded.auth,
            "registered_at": func.now(),
        },
    )
    async with SessionLocal() as session:
        await session.execute(statement)
        await session.commit()
    return Response(status_code=204)


@router.delete("/endpoints", status_code=204)
async def unregister(url: str = Query(...)) -> Response:
    """Forget one device, when its distributor unregisters it. Idempotent: the app
    retries an unregistration it could not deliver, and the row may already be
    gone after a 410 from the push service."""
    async with SessionLocal() as session:
        await session.execute(delete(PushEndpoint).where(PushEndpoint.url == url))
        await session.commit()
    return Response(status_code=204)
