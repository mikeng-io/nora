"""The audience presence is read through (a room's location setting, its roster, the
circles), recorded as it changes: settings and circles in `config_revision`, the roster
in `room_roster`. `audience_at` reads them as of τ and `AudienceHistory` through an interval; a
part with no record is unavailable, never today's value."""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import logging
import socket
import tempfile
import tomllib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.agent.whereis import circles_from_persons
from nora.config.identity import IdentityBackendConfig
from nora.domain.past_days import AudienceSpan, RecordedRoom, RoomKey
from nora.domain.ports import Roster, RosterSource
from nora.domain.presence_circles import CircleSharers
from nora.infra.sql.engine import reading
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_roster import ROOM_ROSTER, RosterState, SqlRoomRosterStore, roster_state
from nora.infra.sql.schema import CONFIG_REVISION, REVISION_BLOB
from nora.infra.sql.snapshot_at import InstructionLoad, in_force
from nora.obs.metrics import Metrics
from nora.persons import Persons, load_persons
from nora.policy import Policy, load_policy

log = logging.getLogger("nora.app.audience")

__all__ = [
    "AudienceHistory", "RecordedAudience", "RecordedRosterAt", "RecordingCircles",
    "RecordingRoster", "audience_at", "record_rosters",
]

T = TypeVar("T")


class RecordingRoster:
    """A `RosterSource` recording each membership or member names that differ
    from the room's last recorded ones. A read whose record fails is served as
    unavailable, counted (`kind="roster"`) and retried on the room's next read."""

    def __init__(
        self, source: RosterSource, *, store: SqlRoomRosterStore, metrics: Metrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.platform = source.platform
        self.source = source
        self._store = store
        self._metrics = metrics
        self._clock = clock
        self._recorded: dict[str, RosterState] = {}

    async def roster(self, *, conversation_id: str) -> Roster:
        roster = await self.source.roster(conversation_id=conversation_id)
        state = roster_state(roster)
        if conversation_id in self._recorded and self._recorded[conversation_id] == state:
            return roster
        try:
            await self._store.record(
                platform=self.platform, conversation_id=conversation_id,
                roster=roster, observed_at=self._clock(),
            )
        except Exception:  # an unrecorded roster is never served: unavailable, retried next read
            log.exception("roster_record_failed platform=%s", self.platform)
            self._metrics.inc("nora_revision_record_failures_total", kind="roster")
            return Roster(available=False)
        self._recorded[conversation_id] = state
        return roster


class RecordingCircles:
    """A `CircleRecord` appending to `config_revision` file `circles` what differs from its
    newest row, which Nora or her public door may have written; `null` is an unreadable read.
    One begun before one already taken writes nothing, and a failed write is retried next read."""

    def __init__(
        self, store: SqlRevisionStore, *, metrics: Metrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._metrics = metrics
        self._clock = clock
        self._lock = asyncio.Lock()
        self._places = itertools.count()
        self._newest = -1

    def __call__(self) -> Callable[[CircleSharers | None], Awaitable[bool]]:
        return functools.partial(self._record, next(self._places))

    async def _record(self, place: int, circles: CircleSharers | None) -> bool:
        content = json.dumps(
            None if circles is None else {c: sorted(p) for c, p in circles.items()},
            sort_keys=True, separators=(",", ":"))
        async with self._lock:
            try:
                if place < self._newest:
                    return await self._store.config_stands(file="circles", content=content)
                self._newest = place
                await self._store.record_config(
                    file="circles", path="", content=content, loaded_at=self._clock(),
                    hostname=socket.gethostname(), changed=True)
            except Exception as error:  # noqa: BLE001 — SQL errors carry the ids written
                log.error("circle_record_failed (%s)", type(error).__name__)
                self._metrics.inc("nora_revision_record_failures_total", kind="circles")
                return False
        return True


class RecordedRosterAt:
    """A `RosterSource` serving the roster recorded at or before `clock()`:
    every read of a past room's members. No record by then is unavailable."""

    def __init__(
        self, engine: AsyncEngine, platform: str, clock: Callable[[], datetime],
    ) -> None:
        self.platform = platform
        self._reads = reading(engine)
        self._clock = clock

    async def roster(self, *, conversation_id: str) -> Roster:
        try:
            async with self._reads.connect() as conn:
                found = await SqlRoomRosterStore.roster_at(
                    conn, platform=self.platform, conversation_id=conversation_id,
                    at=self._clock())
        except Exception:  # the port never raises: a failed read is unavailable
            log.exception("recorded_roster_read_failed platform=%s", self.platform)
            return Roster(available=False)
        return found if found is not None else Roster(available=False)


def record_rosters(
    rosters: Mapping[str, RosterSource], *, store: SqlRoomRosterStore, metrics: Metrics,
) -> dict[str, RosterSource]:
    """Every platform's roster read, recording what it sees."""
    return {
        platform: RecordingRoster(source, store=store, metrics=metrics)
        for platform, source in rosters.items()
    }


@dataclass(frozen=True, slots=True)
class RecordedAudience:
    """One room's audience as recorded at τ. `roster.available` is False for
    a read recorded unreadable; `missing` names each part with no usable
    record at or before τ, and any one makes the whole `unavailable`."""

    status: Literal["ok", "unavailable"]
    listed: bool = False
    location: bool = False
    roster: Roster | None = None
    circles: tuple[frozenset[str], ...] = ()
    missing: tuple[str, ...] = ()


async def audience_at(
    engine: AsyncEngine, *, platform: str, conversation_id: str, at: datetime,
) -> RecordedAudience:
    """The room's location setting, roster and circles as they stood at `at`; the circles
    are identity.toml's, or the `circles` record under the managed backend. A room only a
    whole-server entry admits (its channel directory) is unavailable."""
    missing: list[str] = []
    async with engine.connect() as conn:
        forced = await in_force(conn, at)
        config_text = await _content(conn, forced.config.get("config.toml"))
        policy_text = await _content(conn, forced.config.get("policy.toml"))
        identity_text = await _content(conn, forced.config.get("identity.toml"))
        recorded_circles = await _circles_at(conn, at)
        roster = await SqlRoomRosterStore.roster_at(
            conn, platform=platform, conversation_id=conversation_id, at=at)
    policy: Policy | None = _load(load_policy, "policy.toml", policy_text)
    persons: Persons | None = _load(load_persons, "identity.toml", identity_text)
    listed = location = False
    if policy is None:
        missing.append("policy.toml")
    else:
        convo = policy.conversation(platform, conversation_id)
        if convo is None and policy.registry.in_space(platform, conversation_id):
            missing.append("room")
        elif convo is not None:
            listed, location = True, convo.location
    backend = _backend(config_text)
    circles: tuple[frozenset[str], ...] | None = None
    if backend == "managed":
        circles = recorded_circles
    elif persons is None:
        missing.append("identity.toml")
    else:
        circles = tuple(c.person_ids for c in circles_from_persons(persons))
    if backend is None:
        missing.append("config.toml")
    elif backend == "managed" and circles is None:
        missing.append("circles")
    if roster is None:
        missing.append("roster")
    if missing or circles is None:
        return RecordedAudience(status="unavailable", missing=tuple(missing))
    return RecordedAudience(
        status="ok", listed=listed, location=location, roster=roster, circles=circles)


_CONFIG = ("config.toml", "policy.toml", "identity.toml", "circles")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


#: More contents than an interval holds, unless circles change all the time.
_MOST_READ = 512


class AudienceHistory:
    """`audience_at` for several rooms and every moment of an interval, in two reads however long
    it is, or three where a content is new to it: what a content says never changes, so each is
    fetched and read once."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._reads = reading(engine)
        self._said: dict[tuple[str, str], Any] = {}

    async def __call__(
        self, rooms: Sequence[RoomKey], from_ms: int, to_ms: int,
    ) -> tuple[AudienceSpan, ...]:
        """One span for each stretch of `[from_ms, to_ms)` in which no record changed."""
        since, until = (_EPOCH + timedelta(milliseconds=ms) for ms in (from_ms, to_ms))
        async with self._reads.connect() as conn:
            loads = (await conn.execute(_config_loads(since, until))).all()
            rosters = (await conn.execute(
                _roster_loads(rooms, since, until))).all() if rooms else []
            new = {(r.file, r.content_sha256) for r in loads} - self._said.keys()
            texts = dict((await conn.execute(sa.select(
                REVISION_BLOB.c.sha256, REVISION_BLOB.c.content,
            ).where(REVISION_BLOB.c.sha256.in_({sha for _, sha in new})))).all()
            ) if new else {}
        said = dict(self._said)
        for file, sha in new:
            # A content that is missing may still arrive; one that does not load never will.
            said[(file, sha)] = await asyncio.to_thread(_what_it_says, file, texts.get(sha))
        self._said = {} if len(said) > _MOST_READ else {
            key: value for key, value in said.items() if key not in new or key[1] in texts}
        return _spans(loads, rosters, said, tuple(rooms), from_ms, to_ms)


def _what_it_says(file: str, text: str | None) -> Any:
    """The part of a recorded content that an audience rests on; None where it says nothing."""
    if text is None:
        return None
    if file == "config.toml":
        return _backend(text)
    if file == "policy.toml":
        return _load(load_policy, file, text)
    if file == "circles":
        state = json.loads(text)
        return None if state is None else {c: frozenset(p) for c, p in state.items()}
    persons = _load(load_persons, file, text)
    return None if persons is None else {
        c.circle_id: frozenset(c.person_ids) for c in circles_from_persons(persons)}


def _config_loads(since: datetime, until: datetime) -> sa.Select[Any]:
    """Per file: the load in force when the interval begins, and each one inside it."""
    c, before = CONFIG_REVISION.c, CONFIG_REVISION.alias("before").c
    return sa.select(c.file, c.loaded_at, c.content_sha256).where(sa.or_(*(
        sa.and_(c.file == file, sa.or_(
            c.id == sa.select(before.id).where(
                before.file == file, before.loaded_at <= since,
            ).order_by(before.loaded_at.desc(), before.id.desc()).limit(1).scalar_subquery(),
            sa.and_(c.loaded_at > since, c.loaded_at < until),
        )) for file in _CONFIG))).order_by(c.loaded_at, c.id)


def _roster_loads(rooms: Sequence[RoomKey], since: datetime, until: datetime) -> sa.Select[Any]:
    r, before = ROOM_ROSTER.c, ROOM_ROSTER.alias("before").c
    return sa.select(
        r.platform, r.conversation_id, r.observed_at, r.members, r.outside,
    ).where(sa.or_(*(
        sa.and_(r.platform == platform, r.conversation_id == room, sa.or_(
            r.id == sa.select(before.id).where(
                before.platform == platform, before.conversation_id == room,
                before.observed_at <= since,
            ).order_by(before.observed_at.desc(), before.id.desc()).limit(1).scalar_subquery(),
            sa.and_(r.observed_at > since, r.observed_at < until),
        )) for platform, room in rooms))).order_by(r.observed_at, r.id)


def _spans(
    loads: Sequence[Any], rosters: Sequence[Any], said: Mapping[tuple[str, str], Any],
    rooms: tuple[RoomKey, ...], from_ms: int, to_ms: int,
) -> tuple[AudienceSpan, ...]:
    def moment(at: datetime) -> int:
        # A record counts from the first whole millisecond it stood in full.
        return max(from_ms, -((_EPOCH - at) // timedelta(milliseconds=1)))

    changes: dict[int, list[Any]] = {from_ms: []}
    for load in loads:
        changes.setdefault(moment(load.loaded_at), []).append(load)
    for seen in rosters:
        changes.setdefault(moment(seen.observed_at), []).append(seen)
    files: dict[str, Any] = {}
    members: dict[RoomKey, frozenset[str] | None] = {}
    spans: list[AudienceSpan] = []
    starts = sorted(at for at in changes if at < to_ms)
    for start, end in itertools.pairwise((*starts, to_ms)):
        for change in changes[start]:
            if hasattr(change, "file"):
                files[change.file] = said[(change.file, change.content_sha256)]
            else:
                members[(change.platform, change.conversation_id)] = _who_read(change)
        spans.append(AudienceSpan(
            from_ms=start, to_ms=end,
            # Who shared each circle by the backend in force, None where that is not known.
            circles=files.get({"managed": "circles", "file": "identity.toml"}.get(
                files.get("config.toml") or "", "")),
            rooms={room: _room_then(files.get("policy.toml"), room, members.get(room))
                   for room in rooms}))
    return tuple(spans)


def _who_read(seen: Any) -> frozenset[str] | None:
    """The accounts that could read the room then, or None where that is not known."""
    if seen.members is None or (seen.platform == "discord" and seen.outside is None):
        return None  # A server's list from before it said who of it is in the channel.
    outside = frozenset(seen.outside or ())
    return frozenset(form for member in seen.members if outside.isdisjoint(member)
                     for form in member)


def _room_then(
    policy: Policy | None, room: RoomKey, members: frozenset[str] | None,
) -> RecordedRoom | None:
    if policy is None:
        return None
    convo = policy.conversation(*room)
    if convo is None and policy.registry.in_space(*room):
        return None
    shown = convo is not None and convo.location is True
    return RecordedRoom(unit=(convo.unit or None) if convo and shown else None, members=members)


async def _content(conn: AsyncConnection, load: InstructionLoad | None) -> str | None:
    if load is None:
        return None
    content = (await conn.execute(
        sa.select(REVISION_BLOB.c.content)
        .where(REVISION_BLOB.c.sha256 == load.content_sha256)
    )).scalar_one_or_none()
    return None if content is None else str(content)


async def _circles_at(
    conn: AsyncConnection, at: datetime,
) -> tuple[frozenset[str], ...] | None:
    """The managed circles recorded by `at`; None with no record or an unreadable one."""
    content = (await conn.execute(
        sa.select(REVISION_BLOB.c.content)
        .join(CONFIG_REVISION, CONFIG_REVISION.c.content_sha256 == REVISION_BLOB.c.sha256)
        .where(CONFIG_REVISION.c.file == "circles", CONFIG_REVISION.c.loaded_at <= at)
        .order_by(CONFIG_REVISION.c.loaded_at.desc(), CONFIG_REVISION.c.id.desc())
        .limit(1)
    )).scalar_one_or_none()
    state = None if content is None else json.loads(content)
    if state is None:
        return None
    return tuple(frozenset(people) for people in state.values() if people)


def _backend(text: str | None) -> str | None:
    """The identity backend a recorded config.toml selected, or None."""
    if text is None:
        return None
    try:
        identity = tomllib.loads(text).get("identity", {})
    except tomllib.TOMLDecodeError:
        return None
    backend = identity.get("backend", IdentityBackendConfig.model_fields["backend"].default)
    return backend if backend in ("file", "managed") else None


def _load(loader: Callable[[Path], T], name: str, text: str | None) -> T | None:
    # A recorded file that no longer loads is no usable record: unavailable.
    if text is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / name
        path.write_text(text, encoding="utf-8")
        try:
            return loader(path)
        except Exception:  # noqa: BLE001 — a recorded file that no longer loads is unavailable
            log.warning("recorded %s does not load", name)
            return None

