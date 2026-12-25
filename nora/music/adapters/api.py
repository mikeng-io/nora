"""Route declarations for the `music` contract on Nora's v1 API: a unit's list, its songs, finding
one, a song's sound and picture, and the operations that change the list."""

from __future__ import annotations

import base64
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Page,
    Read,
    ReadRequest,
)
from nora.music.app.operations import Ask, Done, MusicOperations
from nora.music.app.reads import ListView, MusicReads, SongView
from nora.music.domain.model import (
    BANDS,
    LONGEST_SECONDS,
    RATE,
    WORDS_MAX,
    Held,
    OperationKind,
    Reason,
)
from nora.music.domain.ports import PersonNames
from nora.music.domain.rules import Song
from nora.web.v1 import (
    BlobPayload,
    BlobRoute,
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    PersonRef,
)

T = TypeVar("T")
U = TypeVar("U")

_SOUND_TYPE = "audio/mp4"
_PICTURE_TYPE = "image/jpeg"
#: Before a song's id, the key of its picture; the id alone is the key of its sound.
_PICTURE_KEY = "picture-"
_MOST_NUMBER = 2**53 - 1
Unit = Annotated[str, StringConstraints(min_length=1, max_length=128,
                                        pattern=r"^[^\s\x00](?:[^\x00]*[^\s\x00])?$")]
Device = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Words = Annotated[str, StringConstraints(min_length=1, max_length=WORDS_MAX,
                                         pattern=r"^[^\x00]*\S[^\x00]*$")]


class MusicUnitParams(BaseModel):
    """Typed query parameters naming the unit whose music is read."""

    model_config = ConfigDict(extra="forbid")

    unit: Unit


class MusicSongQuery(BaseModel):
    """`POST /v1/music/queries` (`collection='songs'`): songs for words or a link."""

    model_config = ConfigDict(extra="forbid", strict=True)

    unit: Unit
    words: Words


class MusicEntry(BaseModel):
    """A song on the list: `id` is its place on the list, `song` the song and its sound's key,
    `picture` its picture's, which may not be there. Nobody added the one Nora picked."""

    id: str
    song: str
    title: str
    artist: str | None = None
    seconds: int
    picture: str
    added_by: PersonRef | None = None


class MusicNow(BaseModel):
    """What sounds now, and how far it has played at the moment of the answer."""

    song: MusicEntry
    played_seconds: float
    paused: bool


class MusicPlayer(BaseModel):
    """The device that plays. `quiet` when it has not been heard from."""

    device: str
    person: PersonRef
    quiet: bool


class MusicListItem(BaseModel):
    """A unit's one list: what sounds now, what comes next, the device that plays it."""

    unit: str
    revision: int
    now: MusicNow | None = None
    next: list[MusicEntry]
    player: MusicPlayer | None = None


class MusicSongItem(BaseModel):
    """A song Nora found or the unit played, with who last added it. `picture` is the key its
    picture is read by, which may not be there."""

    id: str
    title: str
    artist: str | None = None
    seconds: int
    picture: str
    played_at: datetime | None = None
    added_by: PersonRef | None = None


class MusicLoudness(BaseModel):
    """How loud the song is in each band: `levels` is one byte per band, `rate` times a second,
    each band against its own loud moments. It is first heard at `sounds_from` and last at
    `sounds_to`, in seconds; the silence outside them is only at the two ends."""

    bands: list[int]
    rate: int
    levels: str
    sounds_from: float
    sounds_to: float


class MusicSongDetail(MusicSongItem):
    """A song with its loudness, once its sound was fetched."""

    loudness: MusicLoudness | None = None


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: OperationKind
    unit: Unit


class AddMusicOperation(_Op):
    """Adds a song found by a query; `subject` is the song."""

    kind: Literal["add"]
    subject: UUID


class GoPastMusicOperation(_Op):
    """Goes on from the song on the list at `subject`, because it ended or was skipped."""

    kind: Literal["go_past"]
    subject: UUID


class PauseMusicOperation(_Op):
    """Pauses what sounds now. `playing` when done on the device that plays: told after another
    playing began, it changes nothing."""

    kind: Literal["pause"]
    playing: UUID | None = None


class ResumeMusicOperation(_Op):
    """Resumes what sounds now. `playing` when done on the device that plays: told after another
    playing began, it changes nothing."""

    kind: Literal["resume"]
    playing: UUID | None = None


class PutNextMusicOperation(_Op):
    """Puts the song at `subject` first of what comes next."""

    kind: Literal["put_next"]
    subject: UUID


class RemoveMusicOperation(_Op):
    """Removes the song at `subject` from what comes next."""

    kind: Literal["remove"]
    subject: UUID


class PlayOnMusicOperation(_Op):
    """Makes the device `subject` the one that plays and begins a playing, named by this
    operation's id."""

    kind: Literal["play_on"]
    subject: Device


class StopOnMusicOperation(_Op):
    """Stops the music on the device `subject`, leaving the song where it was."""

    kind: Literal["stop_on"]
    subject: Device


class ReportMusicOperation(_Op):
    """How far the playing `subject` is in the song at `entry`: replaces the report before it.
    `number` only rises."""

    kind: Literal["report"]
    subject: UUID
    number: Annotated[int, Field(ge=1, le=_MOST_NUMBER)]
    entry: UUID | None = None
    played_seconds: Annotated[float, Field(ge=0, le=LONGEST_SECONDS)]


class MusicOperationItem(BaseModel):
    """How an operation ended; `list` is how things stand, when it is answered to a member."""

    id: str
    kind: OperationKind
    unit: str
    outcome: Literal["complete", "rejected"]
    reason: Reason | None = None
    revision: int
    recorded_at: datetime
    list: MusicListItem | None = None


_KINDS: tuple[tuple[str, type[_Op]], ...] = (
    ("add", AddMusicOperation), ("go_past", GoPastMusicOperation),
    ("pause", PauseMusicOperation), ("resume", ResumeMusicOperation),
    ("put_next", PutNextMusicOperation), ("remove", RemoveMusicOperation),
    ("play_on", PlayOnMusicOperation), ("stop_on", StopOnMusicOperation),
    ("report", ReportMusicOperation),
)


def _person(person_id: str | None, names: dict[str, str]) -> PersonRef | None:
    return None if person_id is None else PersonRef(id=person_id, name=names.get(person_id) or None)


def _entry(song: Song, names: dict[str, str]) -> MusicEntry:
    f = song.found
    return MusicEntry(id=song.id, song=f.track, title=f.title, artist=f.by, seconds=f.seconds,
                      picture=f"{_PICTURE_KEY}{f.track}",
                      added_by=_person(song.added_by, names))


def to_list_item(view: ListView) -> MusicListItem:
    """A unit's list as the contract says it, worked out at the moment of the answer."""
    m, names = view.held.music, view.names
    now = m.now and MusicNow(song=_entry(m.now.song, names), played_seconds=m.reached(view.now),
                             paused=m.now.paused)
    player = m.player and MusicPlayer(
        device=m.player.device, person=_person(m.player.person, names) or PersonRef(
            id=m.player.person, name=None), quiet=m.quiet(view.now))
    return MusicListItem(unit=view.unit, revision=m.turn, now=now or None,
                         next=[_entry(s, names) for s in m.next], player=player or None)


def _song_fields(view: SongView) -> dict[str, Any]:
    s = view.song
    return {"id": s.id, "title": s.title, "artist": s.by, "seconds": s.seconds,
            "picture": f"{_PICTURE_KEY}{s.id}", "played_at": s.played_at,
            "added_by": _person(s.last_added_by, view.names)}


def _song_detail(view: SongView) -> MusicSongDetail:
    sound = view.sound
    loudness = sound and MusicLoudness(
        bands=list(BANDS), rate=RATE, levels=base64.b64encode(sound.levels).decode(),
        sounds_from=sound.sounds_from, sounds_to=sound.sounds_to)
    return MusicSongDetail(**_song_fields(view), loudness=loudness or None)


def _map(read: Read[T], project: Any) -> Read[U]:
    payload = project(read.payload) if read.payload is not None else None
    return cast("Read[U]", replace(cast("Any", read), payload=payload))


def _map_page(read: Read[Page[T]], project: Any) -> Read[Page[U]]:
    return _map(read, lambda page: replace(page, items=tuple(map(project, page.items))))


def _person_id(caller: Caller) -> str:
    if caller.person_id is None:
        raise ValueError("the music contract requires a person caller")
    return caller.person_id


def _params(request: ReadRequest) -> MusicUnitParams:
    if not isinstance(request.params, MusicUnitParams):
        raise TypeError("a music read requires its unit")
    return request.params


def music_routes(reads: MusicReads) -> tuple[CollectionRoute[Any], CollectionRoute[Any]]:
    """Declare `GET /v1/music/lists`, `GET /v1/music/songs`, its one song and its query."""

    async def _lists(request: ReadRequest) -> Read[Page[MusicListItem]]:
        read = await reads.list(_person_id(request.caller), _params(request).unit)
        return _map_page(read, to_list_item)

    async def _history(request: ReadRequest) -> Read[Page[MusicSongItem]]:
        read = await reads.history(_person_id(request.caller), _params(request).unit,
                                   cursor=request.cursor,
                                   limit=request.limit or DEFAULT_PAGE_LIMIT)
        return _map_page(read, lambda v: MusicSongItem(**_song_fields(v)))

    async def _song(request: ReadRequest) -> Read[MusicSongDetail]:
        if request.item_id is None:
            raise ValueError("a song read requires its id")
        return _map(await reads.song(_person_id(request.caller), request.item_id), _song_detail)

    async def _find(request: ReadRequest) -> Read[Page[MusicSongItem]]:
        if not isinstance(request.params, MusicSongQuery):
            raise TypeError("a song query requires MusicSongQuery")
        q = request.params
        read = await reads.find(_person_id(request.caller), q.unit, q.words)
        return _map_page(read, lambda v: MusicSongItem(**_song_fields(v)))

    lists = CollectionRoute(
        contract=ContractName.MUSIC, collection="lists", stable_name="music_lists",
        summary="List what the group of a unit is playing and what comes next.",
        item_type=MusicListItem, callers=frozenset({CallerKind.PERSON}), list_handler=_lists,
        query_type=MusicUnitParams,
    )
    songs = CollectionRoute(
        contract=ContractName.MUSIC, collection="songs", stable_name="music_songs",
        summary="List the songs the group of a unit has played.",
        item_type=MusicSongItem, detail_type=MusicSongDetail,
        callers=frozenset({CallerKind.PERSON}), list_handler=_history, item_handler=_song,
        query_type=MusicUnitParams, paged=True, query_body_type=MusicSongQuery,
        query_handler=_find,
    )
    return lists, songs


#: What the `subject` of each kind is to the rules; a pause and a resume are of the unit's list.
_SUBJECTS: dict[OperationKind, str] = {
    "add": "song", "go_past": "entry", "put_next": "entry", "remove": "entry",
    "play_on": "device", "stop_on": "device", "report": "playing",
}


def _ask(body: _Op) -> Ask:
    named: dict[str, Any] = {
        name: str(value) for name in ("entry", "playing")
        if (value := getattr(body, name, None)) is not None
    }
    if body.kind in _SUBJECTS:
        named[_SUBJECTS[body.kind]] = str(getattr(body, "subject"))  # noqa: B009
    return Ask(
        id=str(body.id), kind=body.kind, unit=body.unit, number=getattr(body, "number", None),
        at=getattr(body, "played_seconds", None), **named,
    )


def _people(held: Held) -> frozenset[str]:
    m = held.music
    added = {s.added_by for s in ((m.now.song,) if m.now else ()) + m.next}
    return frozenset(p for p in (*added, m.player and m.player.person) if p)


def _operation_item(done: Done, now: datetime, names: dict[str, str]) -> MusicOperationItem:
    r = done.record
    listed = None
    if done.held is not None:
        listed = to_list_item(ListView(unit=r.unit, held=done.held, names=names, now=now))
    return MusicOperationItem(id=r.id, kind=r.kind, unit=r.unit, outcome=r.outcome,
                              reason=r.reason, revision=r.revision,
                              recorded_at=r.recorded_at, list=listed)


def music_operations_route(operations: MusicOperations, names: PersonNames) -> OperationRoute:
    """Declare `POST /v1/music/operations` and `GET /v1/music/operations/{id}`."""

    async def _submit(request: OperationRequest) -> OperationAnswer[MusicOperationItem]:
        if not isinstance(request.payload, _Op):
            raise TypeError("unexpected music operation payload")
        answer = await operations.apply(_person_id(request.caller), _ask(request.payload))
        done = answer.payload
        payload = None
        if done is not None:
            known = await names(_people(done.held)) if done.held is not None else {}
            payload = _operation_item(done, answer.observed_at, known)
        return cast("OperationAnswer[MusicOperationItem]",
                    replace(cast("Any", answer), payload=payload))

    async def _get(request: ReadRequest) -> Read[MusicOperationItem]:
        if request.item_id is None:
            raise ValueError("an operation read requires its id")
        read = await operations.get_operation(_person_id(request.caller), request.item_id)
        return _map(read, lambda done: _operation_item(done, read.observed_at, {}))

    return OperationRoute(
        contract=ContractName.MUSIC, stable_name="music_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=tuple(OperationKindSpec(kind, model) for kind, model in _KINDS),
        result_type=MusicOperationItem, submit_handler=_submit, get_handler=_get,
    )


def music_blob_route(reads: MusicReads) -> BlobRoute:
    """Declare `GET /v1/music/blobs/{key}`: the sound of a song on the caller's own list, or the
    picture of a song found for their unit."""

    async def _get(caller: Caller, key: str) -> Read[BlobPayload]:
        person = _person_id(caller)
        if key.startswith(_PICTURE_KEY):
            media_type = _PICTURE_TYPE
            read = await reads.picture(person, key.removeprefix(_PICTURE_KEY))
        else:
            media_type = _SOUND_TYPE
            read = await reads.sound(person, key)
        return _map(read, lambda blob: BlobPayload(media_type=media_type, content=blob))

    return BlobRoute(contract=ContractName.MUSIC, stable_name="music_sounds",
                     callers=frozenset({CallerKind.PERSON}),
                     media_types=(_SOUND_TYPE, _PICTURE_TYPE), handler=_get)
