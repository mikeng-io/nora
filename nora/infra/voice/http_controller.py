"""Ask the controller that owns a server's voice connection, by the `voice` contract of Nora's API
(docs/design/api/contracts.md «Sound»). Each request is one operation made for one run of the
connection: it keeps its identity through every attempt, so a lost answer never becomes a second
sound."""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

import aiohttp

from nora.domain.playback_liveness import PlaybackReading
from nora.memory import ActAuthority, EffectRecorder, Outcome

log = logging.getLogger("nora.infra.voice")

#: One attempt, and all attempts of one request. A join waits for the platform as well.
_ATTEMPT_SECONDS, _REQUEST_SECONDS, _JOIN_SECONDS = 10.0, 30.0, 60.0
_FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 0.2, 2.0
#: What the record says of an operation whose run had ended before it came, so that it did nothing.
EARLIER_RUN = "earlier_run"
_CONNECTIONS, _OPERATIONS = "/v1/voice/connections", "/v1/voice/operations"


class VoiceControllerError(Exception):
    """Base for every failure this module reports."""


class VoiceControllerUnavailable(VoiceControllerError):  # noqa: N818 — the callers' word
    """The controller could not be asked, and did nothing."""


class VoiceControllerUncertain(VoiceControllerUnavailable):
    """It was asked and no answer came: it may have been done, and is never asked for anew."""


class VoiceControllerRefused(VoiceControllerError):  # noqa: N818 — the callers' word
    """The controller refused and changed nothing; `reason` is its own word for why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RunEnded(VoiceControllerError):  # noqa: N818 — an outcome, not a fault
    """The connection the request was made for is gone, and every sound on it. `asked_once` says
    that the first attempt was told so: then that run never had it either."""

    def __init__(self, *, asked_once: bool) -> None:
        super().__init__("the voice connection it was made for has ended")
        self.asked_once = asked_once


@dataclass(frozen=True)
class VoiceConnection:
    """One server's connection as its controller tells it."""

    run: str
    state: str
    room: str | None
    events: int
    speaking: int
    playback: PlaybackReading
    since: datetime | None = None

    @property
    def connected(self) -> bool:
        return self.state == "connected"


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _milliseconds(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(1000 * value)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _moment(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return moment if moment is not None and moment.tzinfo is not None else None


def _connection(item: dict[str, Any]) -> VoiceConnection:
    run, state = _text(item.get("run")), _text(item.get("state"))
    if run is None or state is None:
        raise VoiceControllerUnavailable("a connection was told without its run or its state")
    sound = item.get("sounding")
    said: dict[str, Any] = sound if isinstance(sound, dict) else {"state": "idle"}
    unheard, room, since = said.get("unheard"), item.get("room"), _moment(item.get("since"))
    return VoiceConnection(
        run=run, state=state, events=_whole(item.get("events")) or 0,
        since=since,
        room=_text(room.get("id")) if isinstance(room, dict) else None,
        speaking=_whole(item.get("speaking")) or 0,
        playback=PlaybackReading(
            reachable=True, since=since, connected=state == "connected",
            status=_text(said.get("state")),
            position_ms=_milliseconds(said.get("position_seconds")),
            # None, never False, when it was not told: that is not the same as «it is heard».
            autopaused=unheard if isinstance(unheard, bool) else None,
            subscribers=_whole(said.get("takers")), playback_id=_text(said.get("playback"))))


class VoiceControllerClient:
    """The calls to one controller. A session is made for each request, as they are few."""

    def __init__(
        self, base_url: str, credential: str = "", *, effects: EffectRecorder | None = None,
        attempt_seconds: float = _ATTEMPT_SECONDS, request_seconds: float = _REQUEST_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {credential}"}
        self._effects = effects
        self._attempt = aiohttp.ClientTimeout(total=attempt_seconds)
        self._request_seconds = request_seconds

    async def connection(self, guild_id: str) -> VoiceConnection:
        """The connection of a server, idle or not; raises when the controller cannot tell it."""
        try:
            async with aiohttp.ClientSession(timeout=self._attempt) as session:
                status, told = await self._call(session, "GET", _CONNECTIONS, None)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise VoiceControllerUnavailable(f"connections: {type(exc).__name__}") from exc
        payload = told.get("payload")
        items = payload.get("items") if isinstance(payload, dict) else None
        if status != 200 or told.get("outcome") != "ok" or not isinstance(items, list):
            raise VoiceControllerUnavailable(f"connections -> {status}")
        for item in items:
            if isinstance(item, dict) and item.get("id") == guild_id:
                return _connection(item)
        raise VoiceControllerUnavailable("the controller has no such server")

    async def submit(self, kind: str, guild_id: str, run: str, **said: Any) -> dict[str, Any]:
        """Have one thing done, once, on this run of the connection; what its result says."""
        body = {"id": str(uuid4()), "kind": kind, "subject": guild_id, "run": run,
                **{name: value for name, value in said.items() if value is not None}}
        if self._effects is None:
            return await self._until_answered(body)
        return await self._effects.invoke(
            "voice.speech" if kind == "say" else "voice.control",
            f"voice-controller:{guild_id}", body["id"], ActAuthority(None),
            lambda: self._until_answered(body), judge=lambda _result: Outcome("done"))

    async def _until_answered(self, body: dict[str, Any]) -> dict[str, Any]:
        """Send the same operation, under its one identity, until its end is told."""
        kind = body["kind"]
        clock = asyncio.get_running_loop().time
        until = clock() + (_JOIN_SECONDS if kind == "join" else self._request_seconds)
        pause, reached, asked = _FIRST_PAUSE_SECONDS, False, 0
        async with aiohttp.ClientSession(timeout=self._attempt) as session:
            while True:
                asked += 1
                try:
                    status, told = await self._call(session, "POST", _OPERATIONS, body)
                except aiohttp.ClientConnectorError as exc:
                    if not reached:
                        raise VoiceControllerUnavailable(f"{kind}: nobody answers") from exc
                    status, told = 0, {}
                except (aiohttp.ClientError, TimeoutError):
                    status, told, reached = 0, {}, True
                outcome = told.get("outcome")
                result = told.get("payload")
                if outcome == "complete" and isinstance(result, dict):
                    return result
                if outcome == "uncertain":
                    if await self._came_too_late(session, body["id"]):
                        raise RunEnded(asked_once=asked == 1)
                    raise VoiceControllerUncertain(f"{kind}: nobody knows whether it was done")
                if outcome in ("rejected", "denied", "unsupported"):
                    raise VoiceControllerRefused(
                        str((result or {}).get("reason") or outcome))
                if status in (400, 401, 403, 404, 413):
                    # Nobody would do it differently a second time: a setting is wrong.
                    raise self._unended(reached, f"{kind} -> {status}")
                reached = reached or outcome == "pending"
                if clock() + pause >= until:
                    raise self._unended(reached, f"{kind}: no end was told")
                await asyncio.sleep(pause)
                pause = min(2 * pause, _LONGEST_PAUSE_SECONDS)

    @staticmethod
    def _unended(reached: bool, said: str) -> VoiceControllerError:
        """Not done only while nothing of it can have reached the controller."""
        return VoiceControllerUncertain(said) if reached else VoiceControllerUnavailable(said)

    async def _came_too_late(self, session: aiohttp.ClientSession, operation: str) -> bool:
        """Whether its run had ended before it came, which only the controller's record says."""
        try:
            _status, told = await self._call(session, "GET", f"{_OPERATIONS}/{operation}", None)
        except (aiohttp.ClientError, TimeoutError):
            return False
        record = told.get("payload")
        return isinstance(record, dict) and record.get("reason") == EARLIER_RUN

    async def _call(
        self, session: aiohttp.ClientSession, method: str, path: str, body: dict[str, Any] | None,
    ) -> tuple[int, dict[str, Any]]:
        async with session.request(method, self._base_url + path, json=body,
                                   headers=self._headers, allow_redirects=False) as answer:
            try:
                told = await answer.json(content_type=None)
            except ValueError:
                told = None
            return answer.status, told if isinstance(told, dict) else {}


class HttpVoiceSession:
    """One live connection, as the player uses it. The hub and the player share the one object, so
    a run that is adopted is adopted for both."""

    def __init__(
        self, client: VoiceControllerClient, *, guild_id: str, connection: VoiceConnection,
    ) -> None:
        self._client = client
        self._guild_id = guild_id
        self.since: datetime | None = None
        self.adopt(connection)

    def adopt(self, connection: VoiceConnection) -> None:
        """Go on with the connection there is now. Where she was only moved, the sound expected of
        it stays the same."""
        if not self.is_still(connection):
            self.since = connection.since
            self.playback_id: str | None = connection.playback.playback_id
        self._run, self.room = connection.run, connection.room
        #: Its connection was seen to be gone, and none is known in its place.
        self.ended = False

    def is_still(self, connection: VoiceConnection) -> bool:
        """Whether it is this very connection, in whichever room: somebody may have moved her."""
        return connection.connected and self.since is not None and connection.since == self.since

    @property
    def run(self) -> str:
        """The run every request of this session is made for."""
        return self._run

    async def read_playback(self) -> PlaybackReading:
        """What the controller says of the sound now; a controller that says nothing proves
        nothing about it."""
        try:
            connection = await self._client.connection(self._guild_id)
        except VoiceControllerError:
            return PlaybackReading.unreachable()
        if connection.state == "connecting":
            return PlaybackReading.unreachable()  # what it will hold is not known yet
        if self.is_still(connection):
            self.adopt(connection)
        return connection.playback

    async def _was_moved(self) -> bool:
        """After an ended run: whether it is the same connection in another room, taken up now."""
        run = self._run
        await self.read_playback()
        return self._run != run

    async def renew(self, *, room: str | None = None) -> bool:
        """Adopt the connection that took the place of an ended one, in `room` alone if one is
        named. False without one: to go on then could bring a sound back that was stopped."""
        try:
            connection = await self._client.connection(self._guild_id)
        except VoiceControllerError:
            return False
        self.ended = not connection.connected
        if self.ended or (
                room not in (None, connection.room) and not self.is_still(connection)):
            return False
        log.info("voice session for guild %s: its connection was replaced, going on with the "
                 "new one", self._guild_id)
        self.adopt(connection)
        return True

    async def _on_this_run(
        self, ask: Callable[[], Awaitable[dict[str, Any]]],
    ) -> dict[str, Any]:
        """Ask, and once more of the connection that took the place of an ended one."""
        try:
            return await ask()
        except RunEnded:
            # Only somebody who moves her takes the music to another room.
            if not await self.renew(room=self.room):
                raise
            return await ask()

    async def play(
        self, stream_url: str, *,
        duration_seconds: float | None = None, resumable: bool | None = None,
    ) -> None:
        if not stream_url.startswith("https://"):
            raise VoiceControllerRefused("not_an_address")
        # Until it is told, no playback is the expected one: the earlier one has been replaced.
        self.playback_id = None
        done = await self._on_this_run(lambda: self._client.submit(
            "play", self._guild_id, self._run, address=stream_url, seekable=resumable))
        self.playback_id = _text(done.get("playback"))

    async def pause(self) -> None:
        await self._on_this_run(
            lambda: self._client.submit("pause", self._guild_id, self._run))

    async def resume(self) -> None:
        await self._on_this_run(
            lambda: self._client.submit("resume", self._guild_id, self._run))

    async def stop(self) -> None:
        """Stop the sound. An ended connection has none, so that is done as well."""
        await self._end("stop")
        self.playback_id = None

    async def _end(self, kind: str) -> None:
        try:
            await self._client.submit(kind, self._guild_id, self._run)
        except RunEnded:
            if await self._was_moved():
                return await self._end(kind)
            log.info("%s for guild %s: its connection had ended already", kind, self._guild_id)

    async def set_volume(self, volume: float) -> None:
        """`MusicPlayer`'s 0.0-2.0 as the controller's 0-200 percent."""
        percent = max(0, min(200, round(volume * 100)))
        await self._on_this_run(lambda: self._client.submit(
            "set_volume", self._guild_id, self._run, percent=percent))

    async def say(self, audio: bytes, media_type: str) -> None:
        """Say one reply on this very connection. Never asked of another one: that may be in
        another room by now."""
        await self._client.submit(
            "say", self._guild_id, self._run, media_type=media_type,
            audio=base64.b64encode(audio).decode("ascii"))

    async def disconnect(self) -> None:
        """Leave. An ended connection has been left."""
        await self._end("leave")
