"""A speech model in InferMux as a narration provider (0069).

One `POST /v1/audio/speech` per narration, asking for `response_format: opus`.
InferMux encodes the model's PCM to Ogg Opus as it is made and answers
`audio/ogg` in chunks, so playback starts before the take is finished and the
bytes go to the cache file unchanged, as Fish's do. The encoding is InferMux's,
not ours, so every client of its speech models gets it (the user, 2026-12-01).

The voice row says which model and which clip it clones. A voice's `params`:

- `model`: the InferMux model, `drama-3`.
- `reference`, `reference_text`: a WAV on the InferMux host and what it says.
  The path is read by the model server, so it is a path on that host, never in
  this container.
- `max_tokens`, `text_chunk_size`: how Drama 3's server speaks a long text in
  parts, each continuing from the audio of the part before. Both have to fit
  the model's context with the reference; InferMux's models/drama-3.yaml in
  nixcfg has the numbers.

The whole script goes in one request: the server continues each part from the
last, where a request per paragraph would start every paragraph from the clip
alone, which the user heard as lower quality in the voice director.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx

from ..config import settings
from ..llm.gateway import LLMUnavailable

# What InferMux answers for `response_format: opus`. Anything else means the
# encoding did not happen (an InferMux without it passes the request on, and
# audio.cpp then answers a whole WAV), and storing that as .opus would cache
# audio the player cannot read.
OPUS_TYPE = "audio/ogg"


def build_request(text: str, params: dict) -> dict:
    """The `/v1/audio/speech` body for one narration in one voice."""
    model = (params.get("model") or "").strip()
    if not model:
        raise RuntimeError("an infermux voice needs params.model, the InferMux model")
    body: dict = {"model": model, "input": text, "response_format": "opus"}
    if params.get("reference"):
        body["voice_ref"] = {"type": "path", "path": params["reference"]}
        body["reference_text"] = params.get("reference_text") or ""
    if params.get("max_tokens"):
        body["max_tokens"] = int(params["max_tokens"])
    if params.get("text_chunk_size"):
        # audio.cpp reads its options as strings.
        body["options"] = {"text_chunk_size": str(int(params["text_chunk_size"]))}
    return body


async def stream_tts(text: str, *, params: dict) -> AsyncIterator[bytes]:
    """Yield Ogg Opus as InferMux sends it. RuntimeError on a refusal or a reply
    that is not opus; LLMUnavailable when InferMux is not listening (0055)."""
    body = build_request(text, params)
    timeout = httpx.Timeout(settings.tts_infermux_read_timeout_seconds, connect=10.0)
    async with httpx.AsyncClient(
        base_url=settings.llm_base_url, headers=settings.llm_auth_headers(), timeout=timeout
    ) as client:
        try:
            async with client.stream("POST", "/audio/speech", json=body) as reply:
                if reply.status_code != 200:
                    detail = (await reply.aread())[:300].decode(errors="replace")
                    raise RuntimeError(f"InferMux answered {reply.status_code}: {detail}")
                kind = reply.headers.get("content-type", "")
                if not kind.startswith(OPUS_TYPE):
                    raise RuntimeError(
                        f"InferMux answered {kind or 'no content type'}, not {OPUS_TYPE}: "
                        "this InferMux does not encode opus"
                    )
                async for chunk in reply.aiter_bytes():
                    if chunk:
                        yield chunk
        except httpx.ConnectError as exc:
            raise LLMUnavailable(f"InferMux is not listening at {settings.llm_base_url}: {exc}")
