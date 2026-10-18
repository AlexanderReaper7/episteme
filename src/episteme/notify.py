"""Outbound notifications, over UnifiedPush through ntfy (0056, 0064).

One function, `publish`, and one rule: **a notification never fails the work it
reports on**. Every error is caught and logged, and the return value says whether
the push landed anywhere. A digest that cannot be delivered must not turn a good
pipeline run into a failed job, and a lunch menu that is already filed is still
filed when the phone is unreachable.

The phone's Episteme app shows the notification itself, so what goes on the wire
is a small JSON object for the app, `{kind, title, message, priority, path}`,
never ntfy's own publishing format. The app turns `kind` into its Android
notification channel and `path` into the screen a tap opens. The body is
**encrypted** to each device's keys (RFC 8291, `aes128gcm`), so the ntfy server
and its cache hold ciphertext, and a message the app cannot decrypt did not come
from here. The JSON is UTF-8 inside the ciphertext, so `pepparsås` reaches the
lock screen as written; no part of the text travels in an HTTP header.

Where pushes go is the `push_endpoints` table, one row per registered device. No
row is the off switch: nothing is sent and nothing raises.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from typing import Literal

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import delete, select

from .config import settings
from .db import SessionLocal
from .models import PushEndpoint

log = logging.getLogger("episteme.notify")

# ntfy's scale, kept because it is the one the digest was written against: 1 min,
# 3 default, 5 max. The app shows LOW silently, with no sound or vibration, the
# way the ntfy app showed priority 2; the other two are an ordinary notification.
LOW = 2  # a heartbeat nobody needs to act on
DEFAULT = 3
HIGH = 4  # something the reader would want to know before opening the app

#: The app's notification channels, one per event, so lunch can be muted in
#: Android's settings without muting the digest. Renaming one is a change to
#: `push/Notifications.kt` in the same commit.
Kind = Literal["digest", "lunch"]

# UnifiedPush promises delivery of a body up to 4096 bytes, and ntfy refuses a
# larger one on an `up*` topic. The ciphertext adds an 86-byte header, the record
# delimiter and a 16-byte tag (RFC 8188), which leaves this much for the JSON.
MAX_BODY = 4096
_HEADER = 16 + 4 + 1 + 65  # salt, record size, key length, sender's public key
MAX_PLAINTEXT = MAX_BODY - _HEADER - 1 - 16

# How long the push service may hold a push for a phone that is offline. A day:
# a digest is still worth reading at lunch, and yesterday's lunch is not.
TTL_SECONDS = 86400


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def receiver_key(p256dh: str) -> ec.EllipticCurvePublicKey:
    """The device's public key, or ValueError when it is not a P-256 point.

    RFC 8291 §7 requires the check: an off-curve key can leak the sender's
    private key. `from_encoded_point` performs it.
    """
    raw = _b64(p256dh)
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("not an uncompressed P-256 point")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def encrypt(
    plaintext: bytes,
    p256dh: str,
    auth: str,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """One push body, encrypted per RFC 8291 in a single `aes128gcm` record.

    `sender` and `salt` exist for the RFC's worked example (tests/test_notify.py);
    in use both are fresh for every message, which is what the RFC requires.
    """
    ua_public = _b64(p256dh)
    auth_secret = _b64(auth)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    as_public = sender.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    ecdh_secret = sender.exchange(ec.ECDH(), receiver_key(p256dh))
    ikm = _hkdf(auth_secret, ecdh_secret, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    # 0x02 marks the last (here the only) record; no padding follows it.
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return header + ciphertext


def payload(kind: Kind, title: str, message: str, *, priority: int, path: str | None) -> bytes:
    """The JSON the app reads, cut to fit one push.

    Only `message` is cut, from the end: it is the part that can grow (eight
    headlines, a long menu), and a title or a path cut short would be wrong rather
    than merely shorter.
    """
    body: dict[str, object] = {"kind": kind, "title": title, "message": message}
    body["priority"] = priority
    if path:
        body["path"] = path
    while True:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        over = len(data) - MAX_PLAINTEXT
        if over <= 0:
            return data
        text = str(body["message"])
        if not text:
            raise ValueError(f"a push title of {len(title)} characters leaves no room")
        # Cut by bytes, then back off to a character boundary, and add an ellipsis
        # so a cut message does not read as complete. Loops at most a few times:
        # JSON escaping can make a removed character worth more than one byte.
        cut = text.encode("utf-8")[: max(0, len(text.encode("utf-8")) - over - 3)]
        body["message"] = cut.decode("utf-8", errors="ignore") + "…"


@dataclass(frozen=True)
class Target:
    """Where one endpoint's push is POSTed, and whether our token goes with it."""

    url: str
    ours: bool


def target(endpoint: str) -> Target:
    """The URL the worker posts to for `endpoint`, rewritten when it is ours.

    An endpoint on our ntfy names it by its public origin, which the containers
    cannot resolve, so the origin is swapped for `ntfy_base_url`. Only such an
    endpoint gets the bearer token: a device may register any distributor, and our
    token is not for anyone else's server.
    """
    public = settings.ntfy_public_url.strip().rstrip("/")
    base = settings.ntfy_base_url.strip().rstrip("/")
    if public and base and endpoint.startswith(public + "/"):
        return Target(base + endpoint[len(public) :], ours=True)
    return Target(endpoint, ours=False)


async def deliver(
    endpoints: list[PushEndpoint],
    data: bytes,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bool, list[int]]:
    """Push `data` to every endpoint. Returns (landed anywhere, ids that are gone).

    Gone is 404 or 410, the push service saying the registration no longer
    exists; any other failure is logged and the row is kept, because a server
    that is down today is not a device that left.

    `transport` is the injection seam a test uses, the same one `LLMGateway` takes:
    what has to be checked here is the bytes on the wire.
    """
    landed = False
    gone: list[int] = []
    async with httpx.AsyncClient(
        timeout=settings.ntfy_timeout_seconds, transport=transport
    ) as client:
        for endpoint in endpoints:
            where = target(endpoint.url)
            headers = {"Content-Encoding": "aes128gcm", "TTL": str(TTL_SECONDS)}
            if where.ours and settings.ntfy_token:
                headers["Authorization"] = f"Bearer {settings.ntfy_token}"
            try:
                body = encrypt(data, endpoint.p256dh, endpoint.auth)
                response = await client.post(where.url, content=body, headers=headers)
                if response.status_code in (404, 410):
                    gone.append(endpoint.id)
                    log.info("Push endpoint %s is gone (%s)", endpoint.id, response.status_code)
                    continue
                response.raise_for_status()
            except Exception as exc:  # transport, auth, a bad key, a refusing server
                # Warning, not an exception: see the module docstring. The job that
                # called this did its work, and this line is the only record that
                # the reader was not told about it.
                log.warning(
                    "Push to endpoint %s failed: %s", endpoint.id, f"{type(exc).__name__}: {exc}"
                )
                continue
            landed = True
    return landed, gone


async def publish(
    kind: Kind,
    title: str,
    message: str,
    *,
    priority: int = DEFAULT,
    path: str | None = None,
) -> bool:
    """Push one notification to every registered device. Returns whether any
    device's push service accepted it.

    `path` is where a tap goes, a path on this app such as `/c/matsedel#day-…`,
    which the app routes the way it routes a link. None opens the feed.
    """
    try:
        async with SessionLocal() as session:
            endpoints = list((await session.execute(select(PushEndpoint))).scalars())
        if not endpoints:
            log.info("No device registered for push; dropping %r", title)
            return False
        data = payload(kind, title, message, priority=priority, path=path)
        landed, gone = await deliver(endpoints, data)
        if gone:
            async with SessionLocal() as session:
                await session.execute(delete(PushEndpoint).where(PushEndpoint.id.in_(gone)))
                await session.commit()
    except Exception as exc:  # the database, as much as the network
        log.warning("Push failed (%s): %s", title, f"{type(exc).__name__}: {exc}")
        return False
    if landed:
        log.info("Pushed %s: %s", kind, title)
    return landed
