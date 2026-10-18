"""Notifications: the push on the wire, and the words in it (0056, 0064).

A push has no user watching it fail. `publish` swallows every error by design, so
the only thing standing between "the phone buzzed" and "the log has one warning
nobody reads" is a test that asserts the bytes. That is what the `transport` seam
is for, and it is why these tests check the request rather than a mock's call
arguments.

The encryption is checked twice, and the two checks fail for different reasons:
against RFC 8291's own worked example, byte for byte, which catches a derivation
that is wrong; and by decrypting as the phone would, which catches a payload that
is right but cannot be read back.

The wording lives in `digest.compose`, which is pure for exactly this reason: five
states of a pipeline run, each with a different thing to say, none of them worth a
database to check.
"""

import base64
import json
import re
import struct
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from episteme import notify
from episteme.config import settings
from episteme.correspondents.matsedel.posts import day_href
from episteme.correspondents.matsedel.tasks import lunch_message
from episteme.models import PipelineRun, Post, PushEndpoint
from episteme.web.templating import BASE_DIR
from episteme.worker import digest

STATIC = BASE_DIR / "static"
MANIFEST = STATIC / "manifest.webmanifest"
MATSEDEL = Path(__file__).resolve().parent.parent / "src/episteme/correspondents/matsedel"

NTFY_PUBLIC = "https://ntfy.example.ts.net"
NTFY_BASE = "http://host.docker.internal:6003"


@pytest.fixture
def ntfy(monkeypatch):
    monkeypatch.setattr(settings, "ntfy_base_url", NTFY_BASE)
    monkeypatch.setattr(settings, "ntfy_public_url", NTFY_PUBLIC)
    monkeypatch.setattr(settings, "ntfy_token", "tk_secret")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class _Phone:
    """A device's half of RFC 8291: the keys it registers, and the decryption the
    connector does on receipt."""

    def __init__(self) -> None:
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.public = self.private.public_key().public_bytes(
            Encoding.X962, PublicFormat.UncompressedPoint
        )
        self.auth = b"0123456789abcdef"

    def endpoint(self, url: str, id: int = 1) -> PushEndpoint:
        return PushEndpoint(id=id, url=url, p256dh=_b64(self.public), auth=_b64(self.auth))

    def decrypt(self, body: bytes) -> bytes:
        salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
        as_public = body[21 : 21 + idlen]
        assert rs == 4096 and idlen == 65
        ecdh = self.private.exchange(
            ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
        )

        def hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
            return HKDF(hashes.SHA256(), length, salt, info).derive(ikm)

        ikm = hkdf(self.auth, ecdh, b"WebPush: info\x00" + self.public + as_public, 32)
        cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        record = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
        assert record.endswith(b"\x02"), "the single record must carry the last-record delimiter"
        return record[:-1]


def _capture(*statuses: int):
    """A transport that records its requests and answers with `statuses` in turn,
    200 once they run out."""
    seen: list[httpx.Request] = []
    queue = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(queue.pop(0) if queue else 200, text="{}")

    return seen, httpx.MockTransport(handler)


def _lunch() -> bytes:
    return notify.payload(
        "lunch",
        "Lunch on Tuesday",
        "Koppargrillen: Pannbiff med pepparsås",
        priority=notify.DEFAULT,
        path="/c/matsedel#day-2026-09-10",
    )


# --- the encryption ----------------------------------------------------------------


def test_encryption_reproduces_the_rfc_8291_example():
    """Section 5 and Appendix A, with the RFC's fixed sender key and salt."""
    sender = ec.derive_private_key(
        int.from_bytes(_unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1(),
    )
    body = notify.encrypt(
        b"When I grow up, I want to be a watermelon",
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
        "BTBZMqHH6r4Tts7J_aSIgg",
        sender=sender,
        salt=_unb64("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert body == _unb64(
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
        "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
        "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
    )


def test_every_message_gets_a_fresh_key_and_salt():
    """The RFC requires both; a fixed salt with a fixed key repeats a nonce."""
    phone = _Phone()
    endpoint = phone.endpoint("https://x/up1")
    one = notify.encrypt(b"same", endpoint.p256dh, endpoint.auth)
    two = notify.encrypt(b"same", endpoint.p256dh, endpoint.auth)
    assert one[:16] != two[:16] and one[21:86] != two[21:86]


def test_a_key_off_the_curve_is_refused():
    """RFC 8291 §7: an off-curve receiver key can leak the sender's private key."""
    bogus = _b64(b"\x04" + b"\x01" * 64)
    with pytest.raises(ValueError):
        notify.receiver_key(bogus)
    with pytest.raises(ValueError):
        notify.receiver_key(_b64(b"\x02" + b"\x01" * 32))  # compressed form


# --- the payload -------------------------------------------------------------------


def test_the_payload_is_json_for_the_app_in_utf8():
    data = json.loads(_lunch().decode("utf-8"))
    assert data == {
        "kind": "lunch",
        "title": "Lunch on Tuesday",
        "message": "Koppargrillen: Pannbiff med pepparsås",
        "priority": notify.DEFAULT,
        "path": "/c/matsedel#day-2026-09-10",
    }


def test_no_path_is_omitted_rather_than_null():
    data = json.loads(notify.payload("digest", "T", "M", priority=notify.LOW, path=None))
    assert "path" not in data


def test_a_long_message_is_cut_to_fit_one_push():
    """UnifiedPush delivers 4096 bytes and ntfy refuses more on an up* topic. Only
    the message is cut, and it says it was."""
    long_text = "å" * 5000  # two bytes each in UTF-8
    data = notify.payload("digest", "Episteme: 9 new cards", long_text, priority=3, path="/x")
    assert len(data) <= notify.MAX_PLAINTEXT
    parsed = json.loads(data)
    assert parsed["title"] == "Episteme: 9 new cards" and parsed["path"] == "/x"
    assert parsed["message"].endswith("…")
    phone = _Phone()
    endpoint = phone.endpoint("https://x/up1")
    assert len(notify.encrypt(data, endpoint.p256dh, endpoint.auth)) <= notify.MAX_BODY


# --- what goes on the wire ---------------------------------------------------------


async def test_the_phone_can_read_what_is_sent(ntfy):
    phone = _Phone()
    seen, transport = _capture()
    landed, gone = await notify.deliver(
        [phone.endpoint(f"{NTFY_PUBLIC}/upAbC?up=1")], _lunch(), transport=transport
    )
    assert landed and gone == []
    (request,) = seen
    assert request.headers["content-encoding"] == "aes128gcm"
    assert int(request.headers["ttl"]) > 0
    assert b"peppars" not in request.content
    assert phone.decrypt(request.content) == _lunch()
    for _name, value in request.headers.items():
        assert "Lunch" not in value  # no text travels outside the ciphertext


async def test_our_ntfy_is_reached_by_the_address_the_worker_has(ntfy):
    """The endpoint names ntfy by its tailnet name, which no container resolves."""
    seen, transport = _capture()
    await notify.deliver(
        [_Phone().endpoint(f"{NTFY_PUBLIC}/upAbC?up=1")], b"{}", transport=transport
    )
    assert str(seen[0].url) == f"{NTFY_BASE}/upAbC?up=1"
    assert seen[0].headers["authorization"] == "Bearer tk_secret"


async def test_another_distributors_endpoint_is_used_as_given_and_gets_no_token(ntfy):
    """A device may register any distributor. Our token is for our server."""
    seen, transport = _capture()
    await notify.deliver(
        [_Phone().endpoint("https://push.example.org/wp/xyz")], b"{}", transport=transport
    )
    assert str(seen[0].url) == "https://push.example.org/wp/xyz"
    assert "authorization" not in seen[0].headers


async def test_a_lookalike_origin_is_not_ours(ntfy):
    """A prefix match on the bare origin would hand the token to ntfy.example.ts.net.evil."""
    seen, transport = _capture()
    await notify.deliver(
        [_Phone().endpoint(f"{NTFY_PUBLIC}.evil/upAbC")], b"{}", transport=transport
    )
    assert "authorization" not in seen[0].headers


# --- and what happens when it does not land ----------------------------------------


@pytest.mark.parametrize("status", [404, 410])
async def test_a_registration_the_push_service_has_forgotten_is_gone(ntfy, status):
    seen, transport = _capture(status)
    landed, gone = await notify.deliver(
        [_Phone().endpoint(f"{NTFY_PUBLIC}/up1", id=7)], b"{}", transport=transport
    )
    assert (landed, gone) == (False, [7])


async def test_a_refusing_server_keeps_the_device_and_does_not_raise(ntfy):
    """The rule the module exists to keep: a notification never fails the work.

    A 403 is our ACL, not the device having left, so the row stays.
    """
    _, transport = _capture(403)
    landed, gone = await notify.deliver(
        [_Phone().endpoint(f"{NTFY_PUBLIC}/up1")], b"{}", transport=transport
    )
    assert (landed, gone) == (False, [])


async def test_a_dead_host_does_not_raise(ntfy):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nope", request=request)

    landed, gone = await notify.deliver(
        [_Phone().endpoint(f"{NTFY_PUBLIC}/up1")], b"{}", transport=httpx.MockTransport(handler)
    )
    assert (landed, gone) == (False, [])


async def test_one_device_failing_does_not_stop_the_next(ntfy):
    seen, transport = _capture(500, 200)
    landed, _gone = await notify.deliver(
        [_Phone().endpoint(f"{NTFY_PUBLIC}/up1", 1), _Phone().endpoint(f"{NTFY_PUBLIC}/up2", 2)],
        b"{}",
        transport=transport,
    )
    assert landed and len(seen) == 2


async def test_no_registered_device_is_the_off_switch(ntfy, monkeypatch):
    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, statement):
            class _Result:
                def scalars(self):
                    return iter(())

            return _Result()

    monkeypatch.setattr(notify, "SessionLocal", _Session)
    assert await notify.publish("digest", "Title", "Body") is False


def test_every_kind_has_a_channel_in_the_app():
    """A kind the app has no channel for is dropped on the phone with one log line.
    The two lists live in two languages, so this reads the app's out of its source."""
    from typing import get_args

    source = (
        Path(__file__).resolve().parent.parent
        / "android/app/src/main/java/net/episteme/app/push/Notifications.kt"
    ).read_text(encoding="utf-8")
    channels = set(re.findall(r'Channel\("([a-z]+)",', source))
    assert channels == set(get_args(notify.Kind))


# --- registration ------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, detail",
    [
        ({"url": "up1"}, "url"),
        ({"url": "ftp://n/up1"}, "url"),
        ({"p256dh": _b64(b"\x04" + b"\x01" * 64)}, "p256dh"),
        ({"auth": _b64(b"short")}, "auth"),
    ],
)
def test_a_registration_nothing_could_reach_is_refused(change, detail):
    """Refused at registration, not discovered at 06:00 as one warning in a log."""
    from fastapi import HTTPException

    from episteme.web.push import Registration, check

    phone = _Phone()
    good = {
        "url": f"{NTFY_PUBLIC}/up1?up=1",
        "p256dh": _b64(phone.public),
        "auth": _b64(phone.auth),
    }
    check(Registration(**good))
    with pytest.raises(HTTPException) as caught:
        check(Registration(**(good | change)))
    assert caught.value.status_code == 422 and detail in caught.value.detail


# --- the digest's five things to say -----------------------------------------------


def _run(status="succeeded", *, age_hours=6.0, stages=None, error=None) -> PipelineRun:
    now = datetime.now(UTC)
    return PipelineRun(
        started_at=now - timedelta(hours=age_hours + 1),
        finished_at=now - timedelta(hours=age_hours),
        status=status,
        stages=stages if stages is not None else {},
        error=error,
    )


def _cards(count: int) -> list[Post]:
    return [Post(title=f"Card {i}") for i in range(count)]


def test_no_run_at_all_says_so(ntfy):
    title, message, _priority = digest.compose(None, [], datetime.now(UTC))
    assert "no run yet" in title
    assert "Nothing has been written" in message


def test_a_run_older_than_the_night_is_a_warning(ntfy):
    """Silence is the failure mode this catches: no run means no cards, and no
    cards would otherwise read exactly like a quiet night."""
    run = _run(age_hours=settings.digest_stale_hours + 9)
    title, message, priority = digest.compose(run, [], datetime.now(UTC))
    assert title == "Episteme: no run last night"
    assert re.search(r"\d+h ago", message)
    assert priority == notify.HIGH


def test_a_run_that_did_not_succeed_carries_its_error(ntfy):
    run = _run("skipped", error="llama-server unreachable", stages={"embed": 3})
    title, message, priority = digest.compose(run, [], datetime.now(UTC))
    assert title == "Episteme: run skipped"
    assert "llama-server unreachable" in message
    assert "embed 3" in message
    assert priority == notify.HIGH


def test_a_quiet_night_is_low_priority(ntfy):
    title, _message, priority = digest.compose(_run(), [], datetime.now(UTC))
    assert title == "Episteme: nothing new"
    assert priority == notify.LOW


def test_cards_are_headlines_with_a_count_of_the_rest(ntfy):
    run = _run(stages={"embed": 40, "triage": 12, "write": 0, "summarize": 7})
    title, message, _priority = digest.compose(run, _cards(8), datetime.now(UTC))
    assert title == "Episteme: 8 new cards"
    assert message.count("•") == digest.MAX_HEADLINES
    assert "and 3 more" in message
    assert "Card 0" in message and "Card 7" not in message
    # The stages that did nothing are not printed; zero is most stages most nights.
    assert "embed 40 · triage 12 · summarize 7" in message
    assert "write" not in message


def test_one_card_is_not_pluralized(ntfy):
    title, _message, _priority = digest.compose(_run(), _cards(1), datetime.now(UTC))
    assert title == "Episteme: 1 new card"


def test_a_long_title_is_cut_rather_than_wrapped(ntfy):
    long_one = [Post(title="x" * 400)]
    _title, message, _priority = digest.compose(_run(), long_one, datetime.now(UTC))
    assert len(message.splitlines()[0]) <= digest.MAX_TITLE_CHARS + 2  # the bullet


def test_a_card_with_no_title_still_prints(ntfy):
    _title, message, _priority = digest.compose(_run(), [Post(title=None)], datetime.now(UTC))
    assert "Untitled" in message


# --- lunch -------------------------------------------------------------------------


def test_the_day_anchor_is_written_in_one_place():
    """`matsedel_notify` finds today's post by this exact string.

    Two f-strings in two modules would be one rename away from a notification that
    silently never fires, and a job history that records it as having run.
    """
    assert day_href(date(2026, 8, 24)) == "/c/matsedel#day-2026-08-24"
    writers = [
        path.name
        for path in sorted(MATSEDEL.glob("*.py"))
        if "#day-" in path.read_text(encoding="utf-8")
    ]
    assert writers == ["posts.py"]


def test_the_anchor_matches_the_id_the_page_renders():
    week = (MATSEDEL / "templates" / "matsedel_week.html").read_text(encoding="utf-8")
    assert 'id="day-{{ day.date }}"' in week


def test_one_kitchen_per_line_on_a_lock_screen():
    summary = "Koppargrillen: Pannbiff med pepparsås · Kalasboden: Fisksoppa"
    assert lunch_message(summary) == (
        "Koppargrillen: Pannbiff med pepparsås\nKalasboden: Fisksoppa"
    )
    assert lunch_message(None) == ""


# --- the home screen icon ----------------------------------------------------------


def _png_size(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n", f"{path.name} is not a PNG"
    return struct.unpack(">II", header[16:24])


def test_the_manifest_is_linked_from_every_page():
    base = (BASE_DIR / "templates" / "base.html").read_text(encoding="utf-8")
    assert 'rel="manifest"' in base and "manifest.webmanifest" in base


def test_the_manifest_declares_a_standalone_app_at_the_root():
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert data["display"] == "standalone"
    assert data["start_url"] == "/" and data["scope"] == "/"
    assert data["background_color"] == "#000000"  # always dark mode, true black


def test_every_declared_icon_exists_at_the_size_it_claims():
    """A manifest icon that 404s is not an error anywhere: Android installs the
    shortcut with the browser's own glyph on it."""
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    for icon in data["icons"]:
        path = STATIC / icon["src"].removeprefix("/static/")
        assert path.exists(), icon["src"]
        width, height = _png_size(path)
        assert f"{width}x{height}" == icon["sizes"]


def test_a_maskable_icon_ships_alongside_a_plain_one():
    """Only one of the two is a trap either way: a launcher that crops would cut
    the obelisk's tips off a plain icon, and one that does not crop would show a
    maskable icon's padding as dead space around a shrunken mark."""
    icons = json.loads(MANIFEST.read_text(encoding="utf-8"))["icons"]
    assert {icon["purpose"] for icon in icons} == {"any", "maskable"}


def test_the_manifest_is_served_as_a_manifest():
    """Chrome ignores a manifest served as octet-stream, silently."""
    import mimetypes

    import episteme.web.app  # noqa: F401  (registering the type is an import side effect)

    assert mimetypes.guess_type("x.webmanifest")[0] == "application/manifest+json"
