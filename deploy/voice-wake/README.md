# nora-voice-wake

Stage 3 of the voice-channel design (`docs/design/voice/README.md`): the Python
wake gate, and the **only** consumer of the voice-sidecar's TCP seam
(`deploy/voice-sidecar/TRANSPORT.md`). Per-user PCM comes in, openWakeWord
listens for 「喂 Nora」, the utterance that follows is transcribed by the
local `stt` service, and the **words** are told to Nora as a `woken_utterance`
of the `intake` contract, with the voice channel they were heard in. Each
utterance has one `id`, however often it is sent, so Nora takes it in once.

**Audio is transient:** frames are consumed, scored, and dropped — never
written to disk, never queued if a downstream is down. The failure posture
is *no wake → no cost*: an STT failure retries once with `language` unset,
then drops the utterance. Words Nora did not answer for are sent again under
the same `id`, five times over about sixteen seconds, then dropped and counted.

## Pipeline

```
sidecar frames (TCP :4599)        [u32be len][u8 id_len][user_id][pcm]
  -> codec.FrameParser            incremental frame cutter (pure)
  -> audio.stereo_to_mono         48kHz stereo s16le -> 48kHz mono int16
  -> audio.downsample_to_16k      3840-sample blocks -> 1280-sample oww chunks
  -> gate.WakeGate (per user)     LISTENING -(score >= threshold)-> COLLECTING
                                  -1s silence tail / 10s ceiling-> Utterance
  -> stt.transcribe               16kHz mono WAV -> stt:8000 (model=$STT_MODEL, default sensevoice, language=yue)
  -> intake.tell_nora             woken_utterance -> nora:9110, as a service of its own
     (server and channel from the connection's hello frame, not from config)
```

The wake model is per-user stateful (openWakeWord owns the rolling
melspectrogram/embedding windows), so each speaking user gets their own
`openwakeword.Model` instance, reaped after 10 minutes idle.

**int16 is load-bearing:** openWakeWord's predictor must be fed int16 PCM —
float [-1, 1] input silently truncates to 0 and the gate would never fire
(measured in the training lab, `voice-lab/scripts/gate_int16.py`).

## Configuration

Two sources, each owning what it should (AGENTS.md, the three config files).

**config.toml** — bind-mounted read-only at `/app/config.toml` by compose, read
once at boot by `wakegate/config_toml.py`; a change needs `docker compose restart
voice-wake`. Set values with `nora config set …` on the host.

| key | default | meaning |
|---|---|---|
| `[speech.wake].threshold` | `0.5` | wake score that starts collection |
| `[speech.wake].model_path` | `/app/models/喂Nora.onnx` | baked into the image from `models/` (tracked; provenance, sha and metrics in `models/MODEL.md`; candidates and training code in `voice-lab/`) |
| `[speech.wake].stt_model` | `sensevoice` | the wake path's STT engine (latency-bound); voice notes keep `[speech.stt].model` |
| `[speech.wake].vad_enabled` / `.vad_threshold` | `true` / `0.5` | "finished speaking" = Silero VAD hears no speech for the tail; music, TV, fans and mic noise are loud-but-not-speech and no longer hold the gate open (RMS floor under ducked music measured ~1000 vs 400). `false` = RMS fallback |
| `[speech.wake].silence_tail_ms` | `800` | no-speech tail that ends an utterance |
| `[speech.wake].max_utterance_s` | `10` | utterance ceiling |
| `[speech.wake].silence_rms` | `400` | int16 RMS under this reads as silence (RMS fallback only) |
| `[speech.stt].endpoint` / `.language` / `.timeout_seconds` | `http://stt:8000` / `yue` / `30` | the local STT service (shared with Nora's voice-note path) |

**env** — binds only. NO Discord identity: the server arrives on each audio
connection, in the sidecar's hello frame, so ONE gate serves every server and
this container is identical on every deployment (multi-guild, 2026-09-17).
nora resolves that server to the room marked `voice = true` in policy.toml.

| var | default | meaning |
|---|---|---|
| `WAKE_LISTEN_HOST` / `WAKE_LISTEN_PORT` | `0.0.0.0` / `4599` | seam bind (the sidecar connects OUT to here) |
| `WAKE_HEALTH_HOST` / `WAKE_HEALTH_PORT` | `127.0.0.1` / `4601` | where the probes are (loopback only) |
| `NORA_INTAKE_URL` | `http://nora:9110` | Nora's private door; it listens there with `[api] private_host = "0.0.0.0"` |
| `VOICE_WAKE_CREDENTIAL` | — | what Nora knows it by, from `nora auth service`; its recogniser belongs to `[api.services.voice-wake]` |
| `NORA_BRIDGE_TOKEN` | — | what a controller has to say before its sound is taken |

Until 2026-09-17 the model knobs were `WAKE_*` / `STT_*` env vars; they are
ignored now (`deploy/voice-wake/tests/test_config_toml.py` pins that), so there is one answer to
"what threshold / which STT model is running".

## Probes

`GET /live`, `/ready` and `/metrics` name nobody and repeat no words. `/live`
answers whenever the process is up. `/ready` is 503 and names what is missing:
the credential, or the wake model; where no server has a voice it is ready
without them. The `nora_wake_*` metrics count connections, frames, wakes,
utterances and how telling Nora ended, so "no model", "nobody spoke" and
"woke, but the words did not arrive" are told apart.

## Tests

`uv run pytest` — codec against a recorded frame fixture, the resampler, the
gate state machine with a stub scorer (no model, no socket), and the real
v3 ONNX against a TTS 「喂 Nora」 clip when one is reachable (skipped
otherwise). `uv run python smoke_test.py` drives synthetic frames through
the real TCP seam end to end.
