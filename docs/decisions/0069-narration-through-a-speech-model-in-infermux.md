# 0069. Narration through a speech model in InferMux, encoded to opus by InferMux

- Date: 2026-12-01
- Status: built 2026-12-01. Episteme's side is tested; it needs InferMux's opus encoding deployed before Ava can speak, so her voice row is disabled until then
- Amends: [0035](0035-narration-streams-and-tees-to-disk.md), a voice's provider is now one of two.
- Rule: a voice row names its provider, and `tts/providers.py` is the one place that maps the name to the code that speaks, the format stored, and whether it can run here. An `infermux` voice asks InferMux for `response_format: opus` and stores what comes back unchanged; Episteme encodes no audio.

## Context

The user, 2026-12-01: "add drama 3 in infermux to tts providers, and add Ava voice." Drama 3 is Fish Audio's text-to-speech model, served by InferMux on strix's card through audio.cpp (nixcfg `modules/nixos/llm/infermux/config/models/drama-3.yaml`), with a failover lane to the CPU. Ava is the voice director's voice: Drama 3 cloning a 6.6 s clip, `/srv/models/voices/ava.wav` on strix, with its transcript (nixcfg `home/alexander/voice-director.toml`).

Before this, Fish was the only provider and its keyword arguments ran through every caller: the stream endpoint, the narrate stage and `tts/stream.py`. The `params` column was already provider-agnostic for this day (0035).

audio.cpp streams speech only as raw PCM, with no sample rate in the stream; its non-streaming reply is a whole WAV. The first build encoded the PCM to opus here, through ffmpeg in the image. The user, the same day: "the opus encoding should belong in infermux instead. so we can reuse it". InferMux's own record of that is its decision 0033.

## Decision

**The provider is InferMux, not Drama 3.** `provider = "infermux"`, and the voice's `params` name the model: `model`, `reference` and `reference_text` (a path on the InferMux host, read by the model server, never by this container), `max_tokens` and `text_chunk_size`. The editor at `/admin/voices` gets these fields from `PROVIDER_PARAM_SCHEMAS`, with no template change. Another speech model in InferMux is another row.

**One request for the whole script.** Drama 3's server speaks a long text in parts of `text_chunk_size` characters, each continuing from the audio of the part before. A request per paragraph would start every paragraph from the clip alone, which the user heard as lower quality in the voice director ("doing it per sentance lowers quality", 2026-11-25). The cost: a failure late in an article loses the whole take, and the reader presses play again.

**A reply that is not `audio/ogg` is a failure.** An InferMux without the encoder passes the request on, and audio.cpp ignores `opus` and answers a WAV. Stored as `.opus`, that would be a cached file the player cannot read, served as current until the script changes.

**The format belongs to the provider.** `providers.audio_format(voice)`: opus for InferMux, `TTS_AUDIO_FORMAT` for Fish. The cache check and the file name use it.

**The player offers only voices whose provider can run** (`providers.playable`). `/api/voices`, the post page and the app's player answered on `FISH_API_KEY` alone before, so a missing key hid every voice and a present one offered voices that could not run.

The agent's choices:

- **Not through the gateway** (0003). The gateway maps roles to text and embedding models. A voice is a catalog row that names its model and its clip, as a Fish voice names its reference id, so the voice is the role here. It does reach InferMux the gateway's way: `LLM_BASE_URL` and this process's key, so the web's narration is interactive and the worker's batch (0058).
- **`LLMUnavailable` on a refused connect.** The narrate stage loops over posts, and a closed port fails each in turn (0055). The stage already re-raised it, waiting for the day something in it talked to a model.
- **`TTS_INFERMUX_READ_TIMEOUT_SECONDS`, 300 s without a byte.** A cold Drama 3 on the card gave its first audio after 14.5 s. InferMux's CPU lane takes 5 to 29 times the length of the speech by how busy the CPU is (drama-3.yaml), and 120-character parts arrive whole.

## Rejected

- **Encoding here, through ffmpeg in the image.** Built first and replaced the same day by the user's ruling above: every client of InferMux's speech models would need its own encoder.
- **A provider per model (`drama3`).** The request is the same for any audio.cpp speech model; only the params differ.

## Consequences

- An `infermux` voice in the nightly batch (`TTS_ENABLED`) loads Drama 3 on the card and evicts the decode model the next stage needs. The batch is off, and a hand-deferred `narrate?post_id=` is the only way it runs today.
- When the card has no room, InferMux runs Drama 3 on the CPU, where live playback will stall: it speaks slower than it plays.
- Drama 3 reads square brackets as direction (`[whispering]`). `build_script` turns markdown links into their text, but a stray `[1]` in an article reaches the model as a direction.
- The voice director runs Ava through a de-esser (`deesser=i=0.35`, the user: "Avas S:es are s bit harsh"). Narration here does not.

## Measured

2026-12-01, from inside the live web container with its own key: `drama-3` with Ava's clip, `response_format: pcm`, `stream_format: sse`, `max_tokens` 420 and `text_chunk_size` 120, answered 200 with 4.27 s of 44.1 kHz audio for "Good morning. This is a short test of the narration voice.", the first audio after 14.5 s with the model cold, 17.7 s in all.
