"""The `voice` contract, declared once for whoever serves a share of it
(docs/design/api/contracts.md «Sound»): the controller of a voice connection, and the process that
owns that connection and the player on it. The controller is written in Node from the document
these types make, `deploy/voice-sidecar/contract.json`."""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    ServiceRegistration,
)
from nora.domain.operation_records import Effect, OperationRecords
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute, RoomRef

SERVICES = frozenset({CallerKind.SERVICE})
#: The most of one spoken reply, decoded: about three minutes.
MAX_SOUND_BYTES = 8 * 1024 * 1024
#: The same as base64 says it, and the body around it.
_MAX_SOUND_CHARS = 4 * ((MAX_SOUND_BYTES + 2) // 3)
MAX_OPERATION_BYTES = _MAX_SOUND_CHARS + 64 * 1024
_STABLE_NAME = "voice_operations"
#: What the controller's document says it is.
ABOUT_CONTROLLER = ("The controller of Nora's voice connections, to the process that owns them. It "
                    "plays what it is given and reports what happened; it decides nothing.")

Id = Annotated[str, StringConstraints(min_length=1, max_length=128)]
#: Kept in the record and read back in a path, so it holds nothing that a path or a log may not.
OperationId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._~:-]{1,128}$")]


# What is told.


class SoundingItem(BaseModel):
    """The one sound of music on a connection."""

    playback: str = Field(description="Names this playing of it, in what is told of it later.")
    state: Literal["starting", "playing", "paused", "suspended", "resuming"] = Field(
        description="`suspended` while Nora speaks.")
    position_seconds: float = Field(description="How far into the sound it is.")
    unheard: bool = Field(description="It plays, and nothing takes its sound to the room.")
    takers: int | None = Field(
        description="How many connections take its sound, null when it cannot be told.")


class VoiceConnectionItem(BaseModel):
    """A server's voice connection, idle or not. One is told for each server it may join."""

    id: str = Field(description="The server, by the platform's own word.")
    run: str = Field(description="Which connection it is and in which room, or which time without "
                                 "one: a new one with each join, each end and each time somebody "
                                 "moves her. An operation is made for one run.")
    since: AwareDatetime = Field(description="When this connection began, or the time without one. "
                                             "Being moved to another room does not change it.")
    state: Literal["idle", "connecting", "connected"]
    room: RoomRef | None = Field(description="The voice room it is in, by the platform's own word.")
    sounding: SoundingItem | None
    speaking: int = Field(description="How many spoken replies are heard or wait their turn.")
    events: int = Field(description="How many `playback_event`s there were for this server.")


class SongItem(BaseModel):
    """A song on a player's list."""

    title: str
    address: str


class PlayerListItem(BaseModel):
    """What a server's player plays and what comes next. One is told for each server it may play
    on."""

    id: str = Field(description="The server, by the platform's own word.")
    run: str | None = Field(description="The run of the voice connection, null without one.")
    room: RoomRef | None = Field(description="The voice room it is in, by the platform's own word.")
    state: Literal["idle", "playing", "paused"]
    now: SongItem | None
    next: list[SongItem]


# What is asked.


class _Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: OperationId
    subject: Id = Field(description="The server, by the platform's own word.")


class _OnRun(_Operation):
    run: Id = Field(description="The run it is made for, as `connections` or `lists` tells it. "
                                "One made for an earlier run is `uncertain` and does nothing.")


class Join(_OnRun):
    """Connect to a voice room, from a run without a connection. Already being in that room is
    enough; being in another is not."""

    kind: Literal["join"]
    room: Id = Field(description="The voice room, by the platform's own word.")


class Leave(_OnRun):
    """End the connection, and every sound on it."""

    kind: Literal["leave"]


class Say(_OnRun):
    """Say one reply aloud, before any music. Complete once it is in the line to be heard."""

    kind: Literal["say"]
    media_type: Annotated[str, StringConstraints(pattern=r"^audio/(mpeg|wav)$")]
    audio: Annotated[str, StringConstraints(min_length=1, max_length=_MAX_SOUND_CHARS)] = Field(
        description="The sound in base64.")


class Play(_OnRun):
    """Play one sound in place of the one there is."""

    kind: Literal["play"]
    address: Annotated[str, StringConstraints(pattern=r"^https://", max_length=16384)] = Field(
        description="Where the sound is read from. What follows its `?` is never logged.")
    seekable: bool = Field(
        default=True, description="Whether it goes on from where it was after Nora spoke over it.")


class Stop(_OnRun):
    """Stop the sound and stay connected. A sound that was stopped stays stopped."""

    kind: Literal["stop"]


class Pause(_OnRun):
    """Pause what sounds now."""

    kind: Literal["pause"]


class Resume(_OnRun):
    """Go on with what was paused."""

    kind: Literal["resume"]


class SetVolume(_OnRun):
    """Set how loud the music is. Nora's voice keeps its own."""

    kind: Literal["set_volume"]
    percent: Annotated[int, Field(ge=0, le=200)]


class _InRoom(_Operation):
    room: Id = Field(description="The text room it was asked for in, by the platform's own word.")


class Add(_InRoom):
    """Find a song or a list of them and add it, joining the asker's voice room when there is no
    connection yet."""

    kind: Literal["add"]
    accounts: list[Id] = Field(min_length=1, max_length=32,
                               description="Every account of the one who asked.")
    wanted: Annotated[str, StringConstraints(min_length=1, max_length=2000)] = Field(
        description="What to look for, or an address. Never logged.")


class GoPast(_InRoom):
    """Go on from what plays now to the next."""

    kind: Literal["go_past"]


class PutNext(_InRoom):
    """Put the song at `position` first of what comes next."""

    kind: Literal["put_next"]
    position: Annotated[int, Field(ge=1, le=100_000)] = Field(description="Counted from 1.")


class Remove(_InRoom):
    """Take the song at `position` off what comes next."""

    kind: Literal["remove"]
    position: Annotated[int, Field(ge=1, le=100_000)] = Field(description="Counted from 1.")


class Clear(_InRoom):
    """End the music and empty the list. The voice connection stays."""

    kind: Literal["clear"]


class PlaybackEvent(_Operation):
    """What happened on a connection, from its controller to the process that owns it. `id` is the
    event's own."""

    kind: Literal["playback_event"]
    event: Literal["track_finished", "stream_failed", "speech_finished", "connection_lost",
                   "room_emptied"]
    generation: Id = Field(description="The run of the connection it happened on.")
    number: Annotated[int, Field(ge=1)] = Field(
        description="Counts up by one with each event of the server's, while the controller runs.")
    playback: Id | None = None
    room: Id | None = None
    reason: Id | None = Field(default=None, description="Why a stream failed, in one word.")


class VoiceOperationItem(BaseModel):
    """What became of an operation."""

    id: str
    kind: str
    subject: str | None
    outcome: OperationOutcome
    reason: str | None = Field(
        default=None, description="Why it was not done, or why nobody knows.")
    recorded_at: datetime
    run: str | None = Field(default=None, description="Of a `join`: the run it began.")
    playback: str | None = Field(default=None, description="Of a `play`: its playback.")
    song: SongItem | None = Field(
        default=None, description="The song it was about, where there was one.")
    waits: bool = Field(default=False, description="Of an `add`: another song still plays.")


_CONNECTION_KINDS: tuple[type[_Operation], ...] = (
    Join, Leave, Say, Play, Stop, Pause, Resume, SetVolume)
_PLAYER_KINDS: tuple[type[_Operation], ...] = (
    Say, Add, GoPast, PutNext, Remove, Clear, Pause, Resume, SetVolume)


def _kind_of(operation: type[_Operation]) -> str:
    said: str = get_args(operation.model_fields["kind"].annotation)[0]
    return said


CONNECTION_KINDS = frozenset(map(_kind_of, _CONNECTION_KINDS))
PLAYER_KINDS = frozenset(map(_kind_of, _PLAYER_KINDS))
#: Nothing takes one song off this player's list today.
NOT_OFFERED = frozenset({"remove"})
#: A controller, to the process that owns its connection: what happened there, and nothing else.
CONTROLLER = ServiceRegistration(
    name="voice-controller", contracts=frozenset({ContractName.VOICE}),
    kinds=frozenset({"voice.playback_event"}), collections=frozenset())
#: Nora herself, to a process that has a player: every request of it, and never an event.
PLAYER_CALLS = frozenset(f"voice.{kind}" for kind in PLAYER_KINDS)


# How it is served.

_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
ReadLists = Callable[[], Awaitable[Sequence[PlayerListItem]]]
ReadConnections = Callable[[], Awaitable[Sequence[VoiceConnectionItem]]]


def _listed(items: Sequence[Any], source: str) -> Read[Page[Any]]:
    return Read(outcome=ReadOutcome.OK, observed_at=datetime.now(UTC), source=source, scope=_SCOPE,
                payload=Page(tuple(sorted(items, key=lambda item: item.id)), order="id"))


def connections_route(read: ReadConnections, *, source: str) -> CollectionRoute[Any]:
    """The controller's connections, idle ones too."""
    async def _list(_request: ReadRequest) -> Read[Page[VoiceConnectionItem]]:
        return _listed(await read(), source)

    return CollectionRoute(
        contract=ContractName.VOICE, collection="connections", stable_name="voice_connections",
        summary="List the voice connections, each with the run it is in.", callers=SERVICES,
        item_type=VoiceConnectionItem, list_handler=_list)


def lists_route(read: ReadLists, *, source: str) -> CollectionRoute[Any]:
    """The players' lists, idle ones too."""
    async def _list(_request: ReadRequest) -> Read[Page[PlayerListItem]]:
        return _listed(await read(), source)

    return CollectionRoute(
        contract=ContractName.VOICE, collection="lists", stable_name="voice_lists",
        summary="List what each player plays and what comes next.", callers=SERVICES,
        item_type=PlayerListItem, list_handler=_list)


def _operations(
    kinds: Sequence[type[_Operation]], records: OperationRecords, effect: Effect,
    unsupported: frozenset[str] = frozenset(),
) -> OperationRoute:
    return OperationRoute(
        contract=ContractName.VOICE, stable_name=_STABLE_NAME, callers=SERVICES,
        kinds=tuple(OperationKindSpec(_kind_of(kind), kind) for kind in kinds),
        result_type=VoiceOperationItem, unsupported=unsupported,
        max_body_bytes=MAX_OPERATION_BYTES, get_handler=records.get,
        submit_handler=functools.partial(records.submit, effect=effect))


def connection_operations(records: OperationRecords, effect: Effect) -> OperationRoute:
    """What a controller does, as its document says it."""
    return _operations(_CONNECTION_KINDS, records, effect)


def player_operations(records: OperationRecords, effect: Effect) -> OperationRoute:
    """What the process that owns the player and the connection does, the events of its controller
    among it."""
    return _operations((*_PLAYER_KINDS, PlaybackEvent), records, effect, NOT_OFFERED)


def event_operations(records: OperationRecords, effect: Effect) -> OperationRoute:
    """The events alone, for a Nora that owns the connection herself."""
    return _operations((PlaybackEvent,), records, effect)
