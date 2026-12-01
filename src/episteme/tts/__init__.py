"""Text-to-speech narration for posts (Fish Audio, or a speech model in InferMux).

`build_script` turns a post into the spoken text; `providers.stream` turns that
text into audio in a voice, through the voice's provider (`fish.py`, Fish
Audio's live WebSocket, or `infermux.py`, 0069), and `stream.py` tees the
stream to the on-disk cache. The `voices` module is the DB-backed voice
catalog (each voice carries provider-agnostic generation params).

The script/synthesis split is a deliberate seam. Today `build_script` is
deterministic. The planned "preprocessing" step is a local-LLM pass that will
emit an emotion/pronunciation-marked script instead; it slots in ahead of the
provider without it changing.
"""

from .fish import Narration, stream_tts, synthesize
from .script import build_script, script_hash
from .stream import (
    StreamResult,
    media_type_for,
    synthesize_to_file,
    tee_to_client,
)
from .voices import (
    DEFAULT_PROVIDER,
    PROVIDER_PARAM_SCHEMAS,
    ParamField,
    Voice,
    default_voice_id,
    delete_voice,
    flatten_params,
    get_voice,
    list_voices,
    param_schema_for,
    parse_params,
    pick_default,
    reorder_voices,
    set_voice_enabled,
    upsert_voice,
)

__all__ = [
    "Narration",
    "stream_tts",
    "synthesize",
    "build_script",
    "script_hash",
    "StreamResult",
    "media_type_for",
    "synthesize_to_file",
    "tee_to_client",
    "Voice",
    "ParamField",
    "DEFAULT_PROVIDER",
    "PROVIDER_PARAM_SCHEMAS",
    "param_schema_for",
    "parse_params",
    "flatten_params",
    "default_voice_id",
    "delete_voice",
    "get_voice",
    "list_voices",
    "pick_default",
    "reorder_voices",
    "set_voice_enabled",
    "upsert_voice",
]
