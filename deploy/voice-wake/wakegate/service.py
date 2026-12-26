"""The wake gate: the seam's listener, one gate for each speaker, and the probes.

A fired gate's utterance is transcribed by the local `stt` service and told to Nora as text; the
sound is written nowhere. Discord sends packets only while somebody speaks, so an utterance also
ends by the clock: no quiet chunk would ever come to end it.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import aiohttp
import numpy as np
from aiohttp import web

from .audio import BLOCK_48K, OWW_CHUNK, downsample_to_16k, pcm16_to_wav, stereo_to_mono
from .codec import FrameParser, ProtocolError
from .gate import Utterance, WakeGate
from .intake import Heard, tell_nora
from .selftest import log_self_test, run_self_test
from .stt import transcribe

log = logging.getLogger("wakegate.service")

_CHUNK_MS = 80

#: The variable that holds this process's own credential at Nora's private door.
CREDENTIAL_ENV = "VOICE_WAKE_CREDENTIAL"


@dataclass(frozen=True)
class Config:
    listen_host: str = "0.0.0.0"
    listen_port: int = 4599
    health_host: str = "127.0.0.1"
    health_port: int = 4601
    model_path: str = "/app/models/喂Nora.onnx"
    threshold: float = 0.5
    silence_tail_ms: int = 800       # no-speech tail that ends an utterance
    max_utterance_s: float = 10.0
    silence_rms: float = 400.0       # RMS fallback when vad_enabled is false
    vad_enabled: bool = True         # Silero VAD decides "finished speaking"; noise is not speech
    vad_threshold: float = 0.5       # speech probability at/above this = speech
    stt_url: str = "http://stt:8000"
    stt_model: str = "sensevoice"    # the wake path's engine; MUST equal config.example.toml [speech.wake].stt_model
    stt_language: str = "yue"
    stt_timeout_s: float = 30.0
    # Whether any server has a voice at all. Without one nobody will ever be
    # heard here, and nothing is missing.
    voice: bool = True
    nora_url: str = "http://nora:9110"
    # This process's own credential at Nora's private door, and nobody else's.
    nora_credential: str = ""
    # The seam's token (NORA_BRIDGE_TOKEN), which the sidecar's hello carries.
    # Required: run() refuses to serve without it.
    bridge_token: str = ""
    # Bounded admission (security(voice), Aikido round 2): at most this many
    # utterances in flight at once. That is also the cap on concurrent STT
    # requests, since an utterance holds one from transcription to forward.
    max_utterances: int = 4
    # Seam connections held at once. One sidecar connects per guild, so this
    # is the most guilds the gate will serve.
    max_seam_clients: int = 8
    # A frame that has started but not finished within this many seconds is a
    # stalled peer, and its connection is closed. An idle seam is not.
    frame_read_timeout_s: float = 10.0
    # What an admitted utterance has to reach Nora after a stop request; Docker kills after 10 s.
    stop_timeout_s: float = 5.0
    # No guild and no channel: both arrive with each connection, in its hello, so
    # one gate serves every guild.
    idle_timeout_s: float = 600.0


class Speaker(NamedTuple):
    """Somebody speaking in one voice channel of one guild."""

    guild_id: str
    channel_id: str
    user_id: str


@dataclass
class _UserState:
    """Everything the seam knows about one speaking user."""

    gate: WakeGate
    model: object  # openwakeword Model — typed as object: the import is lazy
    vad: object | None  # SileroSpeech (stateful) or None when RMS fallback is configured
    pending48: np.ndarray  # 48 kHz mono int16 not yet downsampled (< one block)
    frames: int = 0
    bytes_in: int = 0
    chunks: int = 0            # 80 ms blocks actually scored
    reported_chunks: int = 0   # chunks at the last scoring report
    wakes: int = 0
    utterances: int = 0
    last_seen: float = field(default_factory=time.time)
    inactivity: asyncio.TimerHandle | None = None  # armed while COLLECTING


def _load_model(model_path: str):
    """Blocking ONNX session setup — always called via asyncio.to_thread.

    openwakeword 0.4.0 (the pinned PyPI release — see pyproject.toml) is
    ONNX-only: no `inference_framework` kwarg, and the model list kwarg is
    `wakeword_model_paths`, not the 0.6.x `wakeword_models`."""
    from openwakeword.model import Model

    return Model(wakeword_model_paths=[model_path])


#: 80 ms chunks per scoring report — 50 is one line per 4 s of speech per
#: speaker, enough to see a near-miss and too few to drown the log.
_SCORE_REPORT_CHUNKS = 50

#: Seconds between `wake summary` lines. Five minutes: frequent enough that a
#: dead gate is visible the same day, rare enough to grep a week of them.
_SUMMARY_INTERVAL_S = 300.0
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)


class WakeService:
    def __init__(self, config: Config) -> None:
        self._cfg = config
        self._started_at = time.time()
        # By speaker, not user: a wake model is stateful, so two guilds would feed one
        # interleaved streams, and words begun in one channel would be told of another.
        self._users: dict[Speaker, _UserState] = {}
        # What was counted, for /metrics; the gates come and go under it.
        self._counts: Counter[str] = Counter()
        self._told: Counter[str] = Counter()
        self._seam: set[asyncio.Task] = set()  # one for each connection it serves
        self._closing = False
        # The utterance tasks this service has started and not yet finished,
        # keyed by speaker. Kept so shutdown can cancel and await them,
        # and so a user's second wake while the first is in flight is refused.
        self._inflight: dict[Speaker, asyncio.Task] = {}
        self._server: asyncio.AbstractServer | None = None
        self._model_available = Path(config.model_path).is_file()
        self._selftest = None  # SelfTestResult once boot has run it
        self._last_summary = 0.0
        if not self._model_available:
            log.warning("wake model %s absent — scoring disabled (healthy-but-idle)",
                        config.model_path)

    # --- frame path ---------------------------------------------------------

    async def _user_state(self, key: Speaker) -> _UserState | None:
        state = self._users.get(key)
        if state is not None:
            return state
        if not self._model_available:
            return None
        model = await asyncio.to_thread(_load_model, self._cfg.model_path)

        def score(chunk: np.ndarray, _model=model) -> float:
            return float(list(_model.predict(chunk).values())[0])

        vad = None
        if self._cfg.vad_enabled:
            from .vad import SileroSpeech  # onnxruntime-backed; loaded per user, stateful

            vad = await asyncio.to_thread(SileroSpeech, self._cfg.vad_threshold)

        state = _UserState(
            gate=WakeGate(
                score=score,
                threshold=self._cfg.threshold,
                silence_tail_chunks=max(1, round(self._cfg.silence_tail_ms / _CHUNK_MS)),
                max_chunks=max(1, round(self._cfg.max_utterance_s * 1000 / _CHUNK_MS)),
                silence_rms=self._cfg.silence_rms,
                speech=vad,
            ),
            model=model,
            vad=vad,
            pending48=np.empty(0, dtype=np.int16),
        )
        self._users[key] = state
        log.info("wake gate armed for user %s in guild %s", key.user_id, key.guild_id)
        return state

    async def _on_frame(self, key: Speaker, pcm: bytes) -> None:
        state = await self._user_state(key)
        if state is None:
            return  # no model — counted nowhere, dropped (healthy-but-idle)
        state.frames += 1
        self._counts["frames"] += 1
        state.bytes_in += len(pcm)
        state.last_seen = time.time()
        mono = stereo_to_mono(pcm)
        state.pending48 = np.concatenate([state.pending48, mono])
        while state.pending48.size >= BLOCK_48K:
            block, state.pending48 = state.pending48[:BLOCK_48K], state.pending48[BLOCK_48K:]
            chunk = downsample_to_16k(block)
            if chunk.size != OWW_CHUNK:
                raise RuntimeError(f"downsampled block is {chunk.size} samples, want {OWW_CHUNK}")
            state.chunks += 1
            utterance = state.gate.feed(chunk)
            if utterance is not None:
                self._fire(key, utterance, state)
        self._report_scoring(key, state)
        self._arm_inactivity(key, state)

    def _report_scoring(self, key: Speaker, state: _UserState) -> None:
        """What the model is SEEING, sampled.

        The gate scores every chunk, and without this a gate that stopped
        firing is indistinguishable from a gate hearing nothing. The peak over
        a window separates the two cases
        that need opposite fixes -- a peak near 0 means the audio reaching the
        model is not speech (a pipeline fault), a peak just under the threshold
        means it is speech the model nearly matched (a model or mic fault).

        Sampled per window, never per chunk: one line every 80 ms would be
        12.5 lines a second per speaker."""
        if state.chunks - state.reported_chunks < _SCORE_REPORT_CHUNKS:
            return
        state.reported_chunks = state.chunks
        peak = state.gate.take_listening_peak()
        log.info(
            "wake scoring: user=%s guild=%s chunks=%d window_peak=%.3f threshold=%.2f",
            key.user_id, key.guild_id, state.chunks, peak, self._cfg.threshold,
        )

    def _fire(self, key: Speaker, utterance: Utterance, state: _UserState) -> None:
        if self._closing:
            return
        state.wakes += 1
        self._counts["wakes"] += 1
        state.model.reset()
        if state.vad is not None:
            state.vad.reset()  # type: ignore[attr-defined]
        # Refused promptly, never queued: an utterance is transient, and a queue
        # would only deliver it late, after the speaker has moved on.
        if key in self._inflight:
            log.warning("wake dropped for user %s in guild %s: utterance still in flight",
                        key.user_id, key.guild_id)
            return
        if len(self._inflight) >= self._cfg.max_utterances:
            log.warning("wake dropped for user %s in guild %s: %d utterances already in flight",
                        key.user_id, key.guild_id, len(self._inflight))
            return
        heard_at = datetime.now(UTC)
        task = asyncio.create_task(self._handle_utterance(key, utterance, state, heard_at))
        self._inflight[key] = task
        task.add_done_callback(lambda t, k=key: self._release(k, t))

    def _release(self, key: Speaker, task: asyncio.Task) -> None:
        if self._inflight.get(key) is task:
            del self._inflight[key]
        if not task.cancelled() and task.exception() is not None:
            log.error("utterance task for user %s in guild %s failed", key.user_id, key.guild_id,
                      exc_info=task.exception())

    async def close(self) -> None:
        """End the seam connections at once. The utterances in flight may still reach Nora, for
        `stop_timeout_s` at most."""
        self._closing = True
        for state in self._users.values():
            if state.inactivity is not None:
                state.inactivity.cancel()
                state.inactivity = None
        seam, telling = list(self._seam), list(self._inflight.values())
        for task in seam:
            task.cancel()
        if telling:
            _, late = await asyncio.wait(telling, timeout=self._cfg.stop_timeout_s)
            if late:
                log.warning("stopping: %d utterances are given up, and Nora may not have them",
                            len(late))
            for task in late:
                task.cancel()
        await asyncio.gather(*seam, *telling, return_exceptions=True)
        self._inflight.clear()

    def _arm_inactivity(self, key: Speaker, state: _UserState) -> None:
        """Re-arm the wall-clock end-pointer on every frame while COLLECTING;
        disarm the moment the gate is back in LISTENING."""
        if state.inactivity is not None:
            state.inactivity.cancel()
            state.inactivity = None
        if state.gate.collecting:
            state.inactivity = asyncio.get_running_loop().call_later(
                self._cfg.silence_tail_ms / 1000, self._on_inactivity, key, state,
            )

    def _on_inactivity(self, key: Speaker, state: _UserState) -> None:
        state.inactivity = None
        if self._users.get(key) is not state:
            return  # reaped or replaced since the timer was armed
        utterance = state.gate.flush()
        if utterance is None:
            return
        log.info("utterance ended by inactivity for user %s (no frame for %d ms)",
                 key.user_id, self._cfg.silence_tail_ms)
        self._fire(key, utterance, state)

    async def _handle_utterance(
        self, key: Speaker, utterance: Utterance, state: _UserState, heard_at: datetime,
    ) -> None:
        """Off the frame path: STT seconds must never stall the next user's
        20 ms frames. Text crosses to Nora; the audio dies here."""
        log.info("wake fired for user %s in guild %s (peak %.3f, %.1fs)",
                 key.user_id, key.guild_id, utterance.peak_score,
                 utterance.audio.size / 16000)
        wav = pcm16_to_wav(utterance.audio)
        timeout = aiohttp.ClientTimeout(total=self._cfg.stt_timeout_s)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            text = await transcribe(
                session, stt_url=self._cfg.stt_url, model=self._cfg.stt_model,
                language=self._cfg.stt_language, wav=wav,
            )
            if text is None:
                self._told["no_words"] += 1
                return  # no wake -> no cost; dropped silently by design
            outcome = await tell_nora(
                session, nora_url=self._cfg.nora_url, credential=self._cfg.nora_credential,
                heard=Heard(guild_id=key.guild_id, channel_id=key.channel_id,
                            user_id=key.user_id, words=text, heard_at=heard_at),
            )
        self._told[outcome] += 1
        if outcome == "complete":
            state.utterances += 1

    # --- TCP seam -----------------------------------------------------------

    async def _on_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        if len(self._seam) >= self._cfg.max_seam_clients:
            log.warning("seam client %s refused: %d seam connections already open",
                        peer, len(self._seam))
            writer.close()
            return
        self._seam.add(serving := asyncio.current_task())
        log.info("seam client connected: %s", peer)
        # One parser per connection, which keeps its guild and channel for its lifetime:
        # the sidecar opens one for each join.
        parser = FrameParser(self._cfg.bridge_token)
        deadline = None
        try:
            while True:
                if parser.pending or parser.guild_id is None:
                    if deadline is None:
                        deadline = (
                            asyncio.get_running_loop().time() + self._cfg.frame_read_timeout_s
                        )
                    async with asyncio.timeout_at(deadline):
                        chunk = await self._read_seam(reader, parser)
                else:
                    deadline = None
                    chunk = await self._read_seam(reader, parser)
                if not chunk:
                    break
                for user_id, pcm in parser.feed(chunk):
                    await self._on_frame(
                        Speaker(parser.guild_id or "", parser.channel_id or "", user_id), pcm)
                if not parser.pending and parser.guild_id is not None:
                    deadline = None
        except ProtocolError as exc:
            # A connection that failed the hello, or broke the format, is closed.
            # Nothing it sent after the fault is read.
            log.warning("seam client %s refused: %s", peer, exc)
        except TimeoutError:
            log.warning("seam client %s stalled mid-frame; closed", peer)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("seam client %s failed", peer)
        finally:
            self._seam.discard(serving)
            writer.close()
            log.info("seam client disconnected: %s", peer)

    async def _read_seam(self, reader: asyncio.StreamReader, parser: FrameParser) -> bytes:
        """One read off the seam. The deadline applies only while a frame is
        part-received: a sidecar is legitimately silent between utterances."""
        if parser.pending:
            return await asyncio.wait_for(reader.read(65536), self._cfg.frame_read_timeout_s)
        return await reader.read(65536)

    async def _reap_idle_users(self) -> None:
        while True:
            await asyncio.sleep(60)
            cutoff = time.time() - self._cfg.idle_timeout_s
            for key in [k for k, s in self._users.items() if s.last_seen < cutoff]:
                log.info("reaping idle wake gate for user %s in guild %s",
                         key.user_id, key.guild_id)
                state = self._users.pop(key)
                if state.inactivity is not None:
                    state.inactivity.cancel()

    # --- probes -------------------------------------------------------------

    def missing(self) -> str | None:
        """Why it could wake nobody or tell nobody, or None."""
        if not self._cfg.voice:
            return None
        if not self._model_available:
            return f"the wake model {self._cfg.model_path} is not there, so nobody is heard"
        if not self._cfg.nora_credential:
            return f"{CREDENTIAL_ENV} is not set, so what is heard can be told to nobody"
        return None

    def metrics(self) -> str:
        """The process's numbers, naming no server and nobody."""
        # Whether a KNOWN wake clip still wakes this process: `fail` with everything
        # else in order is a gate that is up and cannot wake.
        tested = "none" if self._selftest is None else self._selftest.status
        lines: list[str] = []
        for name, kind, value in (
            ("nora_wake_seam_connections", "gauge", len(self._seam)),
            ("nora_wake_gates", "gauge", len(self._users)),
            ("nora_wake_frames_total", "counter", self._counts["frames"]),
            ("nora_wake_wakes_total", "counter", self._counts["wakes"]),
        ):
            lines += [f"# TYPE {name} {kind}", f"{name} {value}"]
        lines.append("# TYPE nora_wake_self_test gauge")
        lines += [f'nora_wake_self_test{{status="{status}"}} {int(status == tested)}'
                  for status in ("pass", "fail", "error", "none")]
        lines.append("# TYPE nora_wake_utterances_total counter")
        lines += [f'nora_wake_utterances_total{{outcome="{outcome}"}} {n}'
                  for outcome, n in sorted(self._told.items())]
        return "\n".join(lines) + "\n"

    def probes(self) -> web.Application:
        """`/live`, `/ready` and `/metrics`, which tell nothing about anybody."""
        async def live(_: web.Request) -> web.Response:
            return web.json_response({"live": True})

        async def ready(_: web.Request) -> web.Response:
            why = self.missing()
            if why is None:
                return web.json_response({"ready": True})
            return web.json_response({"ready": False, "reason": why}, status=503)

        async def metrics(_: web.Request) -> web.Response:
            return web.Response(text=self.metrics(),
                                headers={"Content-Type": "text/plain; version=0.0.4"})

        app = web.Application()
        app.add_routes([web.get("/live", live), web.get("/ready", ready),
                        web.get("/metrics", metrics)])
        return app

    # --- lifecycle ----------------------------------------------------------

    async def _run_boot_self_test(self) -> None:
        """Prove the wake path can wake, once, before any user speaks.

        Uses the REAL model and the real conditioning — see selftest.py for
        why a stub would defeat the purpose. Never fatal: a gate that cannot
        self-test still serves, and the operator's signal is the log line and
        /health rather than a crash loop that would destroy the evidence."""
        if not self._model_available:
            return  # healthy-but-idle: there is no scorer to test
        try:
            model = await asyncio.to_thread(_load_model, self._cfg.model_path)

            def score(chunk: np.ndarray, _model=model) -> float:
                return float(list(_model.predict(chunk).values())[0])

            self._selftest = await asyncio.to_thread(
                run_self_test, score=score, threshold=self._cfg.threshold,
            )
        except Exception as exc:  # noqa: BLE001
            from .selftest import SelfTestResult

            self._selftest = SelfTestResult(
                status="error", peak=0.0, threshold=self._cfg.threshold,
                detail=f"self-test could not run: {type(exc).__name__}: {exc}",
                elapsed_ms=0.0,
            )
        log_self_test(self._selftest)

    def _log_summary(self) -> None:
        """One greppable line saying whether the feature is alive.

        `wake summary` answers "is it dead?" without correlating anything: a
        line with arms climbing and wakes stuck at 0 IS the failure, and it is
        emitted whether or not anyone is speaking."""
        now = time.time()
        if now - self._last_summary < _SUMMARY_INTERVAL_S:
            return
        self._last_summary = now
        arms = sum(1 for _ in self._users)
        log.info(
            "wake summary: gates=%d clients=%d frames=%d chunks=%d wakes=%d "
            "utterances=%d selftest=%s uptime_s=%d",
            arms, len(self._seam),
            sum(s.frames for s in self._users.values()),
            sum(s.chunks for s in self._users.values()),
            sum(s.wakes for s in self._users.values()),
            sum(s.utterances for s in self._users.values()),
            self._selftest.status if self._selftest is not None else "none",
            round(now - self._started_at),
        )

    async def _summary_loop(self) -> None:
        while True:
            await asyncio.sleep(_SUMMARY_INTERVAL_S)
            try:
                self._log_summary()
            except Exception:  # noqa: BLE001 — telemetry must never kill the seam
                log.exception("wake summary failed")

    async def run(self) -> None:
        # Refused, not degraded: a gate that cannot check the hello would accept
        # speech from anything on the private network.
        if not self._cfg.bridge_token:
            raise RuntimeError("NORA_BRIDGE_TOKEN is not set; refusing to serve an open seam")
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def _asked() -> None:
            """The first signal stops the gate, and gives a second one its default: the end."""
            for sig in _STOP_SIGNALS:
                loop.remove_signal_handler(sig)
            stop.set()

        for sig in _STOP_SIGNALS:
            loop.add_signal_handler(sig, _asked)
        runner = web.AppRunner(self.probes(), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, self._cfg.health_host, self._cfg.health_port).start()
        self._server = await asyncio.start_server(
            self._on_client, self._cfg.listen_host, self._cfg.listen_port,
        )
        background = [
            asyncio.create_task(self._reap_idle_users()),
            asyncio.create_task(self._summary_loop()),
        ]
        # AFTER the listeners are up: the seam must not miss a sidecar that
        # reconnects while the model is loading, and the probes must answer
        # during it. The result lands in the log and /metrics when it lands.
        background.append(asyncio.create_task(self._run_boot_self_test()))
        if (why := self.missing()) is not None:
            log.warning("wake gate is not ready: %s", why)
        log.info(
            "wake gate listening on %s:%s (model %s, threshold %.2f, -> %s)",
            self._cfg.listen_host, self._cfg.listen_port,
            self._cfg.model_path if self._model_available else "DISABLED",
            self._cfg.threshold, self._cfg.nora_url,
        )
        try:
            await stop.wait()  # the container's SIGTERM ends us
        finally:
            self._server.close()
            await self.close()  # before the wait, which lasts as long as a connection does
            await self._server.wait_closed()
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await runner.cleanup()
