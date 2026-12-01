"""Which provider speaks a voice, and how (0035, 0069).

A voice row names its provider. This module is the one place that maps that
name to the code that synthesizes, the format it produces, and whether it can
run at all, so the stream endpoint, the narrate stage and the player's voice
list ask the same question and get the same answer.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from ..config import settings
from . import fish, infermux
from .voices import Voice

PROVIDERS = ("fish", "infermux")


def configured(provider: str) -> bool:
    """Whether a voice of this provider can be synthesized here."""
    if provider == "fish":
        return bool(settings.fish_api_key)
    if provider == "infermux":
        return bool(settings.llm_base_url)
    return False


def playable(voices: list[Voice]) -> list[Voice]:
    """The voices whose provider is configured: what the player offers."""
    return [v for v in voices if configured(v.provider)]


def audio_format(voice: Voice) -> str:
    """The format the voice's audio is stored and served in. InferMux encodes
    opus only; Fish's is a setting."""
    return "opus" if voice.provider == "infermux" else settings.tts_audio_format


def model_of(voice: Voice) -> str:
    """The model recorded on `post_audio.model`."""
    if voice.provider == "infermux":
        return str(voice.params.get("model") or "")
    return settings.tts_model


def stream(voice: Voice, text: str) -> AsyncIterator[bytes]:
    """The voice's audio for `text`, as the provider makes it."""
    if voice.provider == "infermux":
        return infermux.stream_tts(text, params=voice.params)
    if voice.provider == "fish":
        return fish.stream_tts(
            text,
            api_key=settings.fish_api_key,
            model=settings.tts_model,
            ref_id=voice.ref_id,
            params=voice.params,
            audio_format=settings.tts_audio_format,
            opus_bitrate=settings.tts_opus_bitrate,
            mp3_bitrate=settings.tts_mp3_bitrate,
            latency=settings.tts_latency,
            base_url=settings.tts_fish_base_url,
        )
    raise RuntimeError(f"no narration provider {voice.provider!r}")
