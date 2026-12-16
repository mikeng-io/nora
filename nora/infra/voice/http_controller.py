"""Control Discord audio over HTTP while the controller owns voice connections. A successful
control response must contain a state snapshot. Status also includes sequence and streaming
information.
"""

from __future__ import annotations

import base64
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

import aiohttp

from nora.domain.playback_liveness import PlaybackReading
from nora.infra.service_auth import service_auth_headers
from nora.memory import ActAuthority, EffectRecorder, Outcome

log = logging.getLogger("nora.infra.voice")


class VoiceControllerError(Exception):
    """Base for every failure this module reports — callers catch this and
    nothing else."""


class VoiceControllerUnavailable(VoiceControllerError):  # noqa: N818 — pinned contract name
    """Treat unreachable controllers and malformed snapshots as unavailable because neither
    establishes playback state.
    """


class GenerationConflict(VoiceControllerError):  # noqa: N818 — pinned contract name
    """Preserve the conflict code because stale generations can be reconciled while arbiter
    refusals require a different response.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class VoiceControllerRejected(VoiceControllerError):  # noqa: N818 — pinned contract name
    """HTTP 400 — the controller understood the request and refused it
    (`wrong_guild`, `percent_out_of_range`). Carries the controller's own
    `error` reason string."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class VoiceControllerNoConnection(VoiceControllerUnavailable):
    """A missing guild means the controller has no connection. Preserve unavailable handling for
    callers that cannot act on that distinction.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class VoiceControllerClient:
    """Use per-call HTTP sessions because control traffic is sparse and sessions must not
    survive reconnects.
    """

    def __init__(
        self,
        base_url: str,
        *,
        session: aiohttp.ClientSession | None = None,
        timeout_seconds: float = 30.0,
        effects: EffectRecorder | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._effects = effects
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    async def join(
        self, guild_id: str, channel_id: str, *, request_id: str,
    ) -> dict[str, Any]:
        """`POST /voice/join` — idempotent when already in that channel; 409
        `connected_elsewhere` when it is not."""
        return await self._control(
            "/voice/join",
            {"guild_id": guild_id, "channel_id": channel_id, "request_id": request_id},
        )

    async def exit(self, generation: str, *, guild_id: str, request_id: str) -> dict[str, Any]:
        """`POST /voice/exit` — stop everything and destroy the connection."""
        return await self._control(
            "/voice/exit",
            {"guild_id": guild_id, "generation": generation, "request_id": request_id},
        )

    async def play(
        self,
        generation: str,
        stream_url: str,
        *,
        guild_id: str,
        title: str | None = None,
        duration_seconds: float | None = None,
        resumable: bool | None = None,
        request_id: str,
    ) -> dict[str, Any]:
        """Replace the current track because the controller has no queue. False ends a
        nonseekable source on preemption instead of restarting it. None keeps controller
        defaults.
        """
        body: dict[str, Any] = {
            "guild_id": guild_id, "generation": generation,
            "stream_url": stream_url, "request_id": request_id,
        }
        if title is not None:
            body["title"] = title
        if duration_seconds is not None:
            body["duration_seconds"] = duration_seconds
        if resumable is not None:
            body["resumable"] = resumable
        return await self._control("/music/play", body)

    async def music_cancel(
        self, generation: str, *, guild_id: str, request_id: str,
    ) -> dict[str, Any]:
        """`POST /music/stop` — stop the music slot, STAY connected. A no-op
        (200) when idle."""
        return await self._control(
            "/music/stop",
            {"guild_id": guild_id, "generation": generation, "request_id": request_id},
        )

    async def pause(
        self, generation: str, *, guild_id: str, request_id: str,
    ) -> dict[str, Any]:
        """`POST /music/pause` — 409 `pause_during_speech` when speech holds
        the pipeline (surfaces as `GenerationConflict`)."""
        return await self._control(
            "/music/pause",
            {"guild_id": guild_id, "generation": generation, "request_id": request_id},
        )

    async def resume(
        self, generation: str, *, guild_id: str, request_id: str,
    ) -> dict[str, Any]:
        return await self._control(
            "/music/resume",
            {"guild_id": guild_id, "generation": generation, "request_id": request_id},
        )

    async def set_volume(
        self, generation: str, percent: int, *, guild_id: str, request_id: str,
    ) -> dict[str, Any]:
        """`POST /music/volume` — `percent` is 0-200 (400
        `percent_out_of_range` otherwise)."""
        return await self._control(
            "/music/volume",
            {"guild_id": guild_id, "generation": generation,
             "percent": percent, "request_id": request_id},
        )

    async def stream(
        self,
        generation: str,
        audio: bytes,
        *,
        media_type: str,
        guild_id: str | None = None,
        request_id: str,
    ) -> dict[str, Any]:
        """Submit bounded synthesized audio for speech preemption; this is the only speech path.
        Distinguish stale generations from a full speech queue.
        """
        body: dict[str, Any] = {
            "generation": generation,
            "audio_b64": base64.b64encode(audio).decode("ascii"),
            "media_type": media_type,
            "request_id": request_id,
        }
        if guild_id is not None:
            body["guild_id"] = guild_id
        return await self._control("/stream", body)

    async def status(self, guild_id: str) -> dict[str, Any]:
        """Qualify status by guild because one controller serves multiple connections."""
        return await self._request("GET", f"/voice/status?guild_id={guild_id}", None)

    async def _control(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Require a state snapshot because HTTP success alone cannot confirm a control action."""
        if self._effects is None:
            return await self._control_request(path, body)

        async def call() -> dict[str, Any]:
            return await self._control_request(path, body)

        return await self._effects.invoke(
            "voice.speech" if path == "/stream" else "voice.control",
            f"voice-controller:{body.get('guild_id', '')}", str(body.get("request_id") or ""),
            ActAuthority(None), call, judge=lambda _result: Outcome("done"),
        )

    async def _control_request(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = await self._request("POST", path, body)
        state = payload.get("state")
        if not isinstance(state, dict):
            raise VoiceControllerUnavailable(
                f"{path} answered {payload!r} — no state snapshot in the success body"
            )
        return state

    async def _request(
        self, method: str, path: str, body: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if self._session is not None:
            return await self._call(self._session, method, path, body)
        async with aiohttp.ClientSession(timeout=self._timeout) as session:
            return await self._call(session, method, path, body)

    async def _call(
        self,
        session: aiohttp.ClientSession,
        method: str,
        path: str,
        body: dict[str, Any] | None,
    ) -> dict[str, Any]:
        try:
            async with session.request(
                method, f"{self._base_url}{path}", json=body,
                headers=service_auth_headers(),
            ) as resp:
                try:
                    payload: Any = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001 — any parse failure maps below
                    payload = None
                if 200 <= resp.status < 300:
                    if not isinstance(payload, dict):
                        raise VoiceControllerUnavailable(
                            f"{path} answered HTTP {resp.status} with an unparseable body"
                        )
                    return payload
                reason = payload.get("error") if isinstance(payload, dict) else None
                if not isinstance(reason, str) or not reason:
                    reason = f"http_{resp.status}"
                if resp.status == 409:
                    raise GenerationConflict(reason)
                if resp.status == 400:
                    raise VoiceControllerRejected(reason)
                if resp.status == 404 and reason == "unknown_guild":
                    raise VoiceControllerNoConnection(reason)
                raise VoiceControllerUnavailable(
                    f"{path} answered HTTP {resp.status} ({reason})"
                )
        except VoiceControllerError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise VoiceControllerUnavailable(
                f"{path}: {exc or type(exc).__name__}"
            ) from exc


class HttpVoiceSession:
    """Implement the player protocol structurally because infrastructure cannot import the
    platform layer. The hub and player share one session so adopting a new generation updates
    both.
    """

    def __init__(
        self, client: VoiceControllerClient, *, guild_id: str, generation: str,
    ) -> None:
        self._client = client
        self._guild_id = guild_id
        self._generation = generation
        self.playback_id: str | None = None

    @property
    def generation(self) -> str:
        return self._generation

    async def read_playback(self) -> PlaybackReading:
        """A playback id can survive silent states, so judge progress from status samples. An
        unreadable controller means unknown activity.
        """
        try:
            status = await self._client.status(self._guild_id)
        except VoiceControllerError:
            return PlaybackReading.unreachable()
        if not isinstance(status, dict):
            return PlaybackReading.unreachable()
        player = status.get("player")
        if not isinstance(player, dict):
            return PlaybackReading.unreachable()

        def _int(value: object) -> int | None:
            return value if isinstance(value, int) and not isinstance(value, bool) else None

        player_status = player.get("status")
        playback_id = status.get("playback_id")
        autopaused = status.get("autopaused")
        return PlaybackReading(
            reachable=True,
            status=player_status if isinstance(player_status, str) else None,
            position_ms=_int(player.get("position_ms")),
            # `None`, never `False`, when the controller does not serve the
            # field: "this build cannot tell me" must not read as "it is
            # fine".
            autopaused=autopaused if isinstance(autopaused, bool) else None,
            subscribers=_int(status.get("subscribers")),
            playback_id=playback_id if isinstance(playback_id, str) else None,
        )

    @property
    def guild_id(self) -> str:
        return self._guild_id

    async def _reconcile_generation(self) -> bool:
        """Return False without a live generation because retrying could revive stopped audio."""
        try:
            status = await self._client.status(self._guild_id)
        except VoiceControllerError:
            return False
        if status.get("voice") != "connected":
            return False
        generation = status.get("generation")
        if not isinstance(generation, str) or not generation:
            return False
        log.info(
            "voice session for guild %s: adopting generation %s after a "
            "generation conflict (controller restarted or re-joined)",
            self._guild_id, generation,
        )
        self._generation = generation
        playback_id = status.get("playback_id")
        self.playback_id = playback_id if isinstance(playback_id, str) else None
        return True

    async def _with_reconcile(
        self, verb: Callable[[str], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        """Retry only stale generations with a new id because the first rejection is cached."""
        try:
            return await verb(self._request_id())
        except GenerationConflict as exc:
            if exc.reason != "generation_conflict":
                raise
            if not await self._reconcile_generation():
                raise
            return await verb(self._request_id())

    async def play(
        self, stream_url: str, *,
        duration_seconds: float | None = None, resumable: bool | None = None,
    ) -> None:
        state = await self._with_reconcile(
            lambda request_id: self._client.play(
                self._generation, stream_url, guild_id=self._guild_id,
                duration_seconds=duration_seconds, resumable=resumable,
                request_id=request_id,
            )
        )
        playback_id = state.get("playback_id")
        self.playback_id = playback_id if isinstance(playback_id, str) else None

    async def pause(self) -> None:
        await self._with_reconcile(
            lambda request_id: self._client.pause(
                self._generation, guild_id=self._guild_id, request_id=request_id,
            )
        )

    async def resume(self) -> None:
        await self._with_reconcile(
            lambda request_id: self._client.resume(
                self._generation, guild_id=self._guild_id, request_id=request_id,
            )
        )

    async def stop(self) -> None:
        """Accept stale generations without retry because their music slot is already gone,
        allowing local teardown to finish.
        """
        try:
            await self._client.music_cancel(
                self._generation, guild_id=self._guild_id, request_id=self._request_id(),
            )
        except GenerationConflict as exc:
            if exc.reason != "generation_conflict":
                raise
            log.info(
                "music stop for guild %s: generation already invalid — "
                "the music slot is definitionally stopped",
                self._guild_id,
            )
        self.playback_id = None

    async def set_volume(self, volume: float) -> None:
        """`MusicPlayer`'s 0.0-2.0 linear multiplier → the controller's
        0-200 percent."""
        percent = max(0, min(200, round(volume * 100)))
        await self._with_reconcile(
            lambda request_id: self._client.set_volume(
                self._generation, percent, guild_id=self._guild_id,
                request_id=request_id,
            )
        )

    async def disconnect(self) -> None:
        """Accept a generation conflict because a connection already gone satisfies the
        requested exit.
        """
        try:
            await self._client.exit(
                self._generation, guild_id=self._guild_id, request_id=self._request_id(),
            )
        except GenerationConflict:
            log.info(
                "voice exit for guild %s: generation already invalid — treated as done",
                self._guild_id,
            )

    @staticmethod
    def _request_id() -> str:
        return str(uuid4())
