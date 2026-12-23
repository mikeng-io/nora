"""The audience presence is read through (a room's location setting, its roster, the
circles), recorded as it changes: settings and circles in `config_revision`, the roster
in `room_roster`. `audience_at` reads them as of τ and `audience_over` through an interval; a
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
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.agent.whereis import circles_from_persons
from nora.config_identity import IdentityBackendConfig
from nora.domain.past_days import AudienceSpan, RecordedRoom, RoomKey
from nora.domain.ports import Roster, RosterSource
from nora.domain.presence_circles import CircleSharers
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_roster import ROOM_ROSTER, RosterState, SqlRoomRosterStore, roster_state
from nora.infra.sql.schema import CONFIG_REVISION, REVISION_BLOB
from nora.infra.sql.snapshot_at import InstructionLoad, in_force
from nora.obs.metrics import Metrics
from nora.persons import Persons, load_persons
from nora.policy import Policy, load_policy

log = logging.getLogger("nora.app.audience")

__all__ = [
    "RecordedAudience", "RecordedRosterAt", "RecordingCircles", "RecordingRoster", "audience_at",
    "audience_over", "record_rosters",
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
    """A `CircleRecord` appending each change to `config_revision` file `circles`, `null` for
    an unreadable read. A read begun before one already taken writes nothing, so it never
    stands as newer; a failed write is counted (`kind="circles"`) and retried next read."""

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
        self._held: str | None = None  # the content last recorded; None: not known

    def __call__(self) -> Callable[[CircleSharers | None], Awaitable[bool]]:
        return functools.partial(self._record, next(self._places))

    async def _record(self, place: int, circles: CircleSharers | None) -> bool:
        content = json.dumps(
            None if circles is None else {c: sorted(p) for c, p in circles.items()},
            sort_keys=True, separators=(",", ":"))
        async with self._lock:
            if content != self._held and place < self._newest:
                return False
            self._newest = max(self._newest, place)
            if content == self._held:
                return True
            self._held = None  # unknown until the write is known to have landed
            try:
                await self._store.record_config(
                    file="circles", path="", content=content, loaded_at=self._clock(),
                    hostname=socket.gethostname())
            except Exception as error:  # noqa: BLE001 — SQL errors carry the ids written
                log.error("circle_record_failed (%s)", type(error).__name__)
                self._metrics.inc("nora_revision_record_failures_total", kind="circles")
                return False
            self._held = content
        return True


class RecordedRosterAt:
    """A `RosterSource` serving the roster recorded at or before `clock()`:
    every read of a past room's members. No record by then is unavailable."""

    def __init__(
        self, engine: AsyncEngine, platform: str, clock: Callable[[], datetime],
    ) -> None:
        self.platform = platform
        self._engine = engine
        self._clock = clock

    async def roster(self, *, conversation_id: str) -> Roster:
        try:
            async with self._engine.connect() as conn:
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


async def audience_over(
    engine: AsyncEngine, rooms: Sequence[RoomKey], from_ms: int, to_ms: int,
) -> tuple[AudienceSpan, ...]:
    """`audience_at` for several rooms and every moment of `[from_ms, to_ms)`, in two reads
    however long it is: one span for each stretch in which no record changed."""
    since, until = (_EPOCH + timedelta(milliseconds=ms) for ms in (from_ms, to_ms))
    async with engine.connect() as conn:
        loads = (await conn.execute(_config_loads(since, until))).all()
        rosters = (await conn.execute(_roster_loads(rooms, since, until))).all() if rooms else []
    return await asyncio.to_thread(_spans, loads, rosters, tuple(rooms), from_ms, to_ms)


def _config_loads(since: datetime, until: datetime) -> sa.Select[Any]:
    """Per file: the load in force when the interval begins, and each one inside it."""
    c = CONFIG_REVISION.c
    before = sa.select(c.id).where(c.file.in_(_CONFIG), c.loaded_at <= since).ext(
        distinct_on(c.file)).order_by(c.file, c.loaded_at.desc(), c.id.desc())
    return sa.select(c.file, c.loaded_at, REVISION_BLOB.c.content).select_from(
        CONFIG_REVISION.outerjoin(REVISION_BLOB, REVISION_BLOB.c.sha256 == c.content_sha256),
    ).where(c.file.in_(_CONFIG), sa.or_(
        c.id.in_(before), sa.and_(c.loaded_at > since, c.loaded_at < until),
    )).order_by(c.loaded_at, c.id)


def _roster_loads(rooms: Sequence[RoomKey], since: datetime, until: datetime) -> sa.Select[Any]:
    r = ROOM_ROSTER.c
    mine = sa.tuple_(r.platform, r.conversation_id).in_(list(rooms))
    before = sa.select(r.id).where(mine, r.observed_at <= since).ext(
        distinct_on(r.platform, r.conversation_id),
    ).order_by(r.platform, r.conversation_id, r.observed_at.desc(), r.id.desc())
    return sa.select(r.platform, r.conversation_id, r.observed_at, r.members).where(
        mine, sa.or_(r.id.in_(before), sa.and_(r.observed_at > since, r.observed_at < until)),
    ).order_by(r.observed_at, r.id)


def _spans(
    loads: Sequence[Any], rosters: Sequence[Any], rooms: tuple[RoomKey, ...],
    from_ms: int, to_ms: int,
) -> tuple[AudienceSpan, ...]:
    def moment(at: datetime) -> int:
        # A record counts from the first whole millisecond it stood in full.
        return max(from_ms, -((_EPOCH - at) // timedelta(milliseconds=1)))

    changes: dict[int, list[Any]] = {from_ms: []}
    for load in loads:
        changes.setdefault(moment(load.loaded_at), []).append(load)
    for seen in rosters:
        changes.setdefault(moment(seen.observed_at), []).append(seen)
    policies: dict[str, Policy | None] = {}
    files: dict[str, str | None] = {}
    members: dict[RoomKey, frozenset[str] | None] = {}
    spans: list[AudienceSpan] = []
    starts = sorted(at for at in changes if at < to_ms)
    for start, end in itertools.pairwise((*starts, to_ms)):
        for change in changes[start]:
            if hasattr(change, "file"):
                files[change.file] = change.content
            else:
                members[(change.platform, change.conversation_id)] = (
                    None if change.members is None
                    else frozenset(form for member in change.members for form in member))
        text = files.get("policy.toml")
        if text is not None and text not in policies:
            policies[text] = _load(load_policy, "policy.toml", text)
        policy = None if text is None else policies[text]
        spans.append(AudienceSpan(
            from_ms=start, to_ms=end, circles=_sharers(files),
            rooms={room: _room_then(policy, room, members.get(room)) for room in rooms}))
    return tuple(spans)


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


def _sharers(files: Mapping[str, str | None]) -> dict[str, frozenset[str]] | None:
    """Who shared each circle by the backend that was in force, None where that is not known."""
    backend = _backend(files.get("config.toml"))
    if backend == "managed":
        content = files.get("circles")
        state = None if content is None else json.loads(content)
        return None if state is None else {c: frozenset(p) for c, p in state.items()}
    persons = _load(load_persons, "identity.toml", files.get("identity.toml"))
    if backend is None or persons is None:
        return None
    return {c.circle_id: frozenset(c.person_ids) for c in circles_from_persons(persons)}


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

