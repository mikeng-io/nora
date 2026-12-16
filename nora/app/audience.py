"""The audience presence is read through (a room's location setting, its
roster, the circles), recorded as it changes: settings and circles in
`config_revision`, the roster in `room_roster` (`RecordingRoster`).
`audience_at` reads them as of τ; a part with no record is unavailable,
never today's value."""

from __future__ import annotations

import logging
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.agent.whereis import circles_from_persons
from nora.config_identity import IdentityBackendConfig
from nora.domain.ports import Roster, RosterSource
from nora.infra.sql.room_roster import RosterState, SqlRoomRosterStore, roster_state
from nora.infra.sql.schema import REVISION_BLOB
from nora.infra.sql.snapshot_at import InstructionLoad, in_force
from nora.obs.metrics import Metrics
from nora.persons import Persons, load_persons
from nora.policy import Policy, load_policy

log = logging.getLogger("nora.app.audience")

__all__ = [
    "RecordedAudience", "RecordedRosterAt", "RecordingRoster", "audience_at", "record_rosters",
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
    """The room's location setting, roster and circles as they stood at `at`.
    Circles are identity.toml's, so a managed backend's are unavailable, as is
    a room only a whole-server entry admits (its channel directory)."""
    missing: list[str] = []
    async with engine.connect() as conn:
        forced = await in_force(conn, at)
        config_text = await _content(conn, forced.config.get("config.toml"))
        policy_text = await _content(conn, forced.config.get("policy.toml"))
        identity_text = await _content(conn, forced.config.get("identity.toml"))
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
    if persons is None:
        missing.append("identity.toml")
    backend = _backend(config_text)
    if backend is None:
        missing.append("config.toml")
    elif backend != "file":
        missing.append("circles")  # managed circle observations are not recorded
    if roster is None:
        missing.append("roster")
    if missing or persons is None:
        return RecordedAudience(status="unavailable", missing=tuple(missing))
    return RecordedAudience(
        status="ok", listed=listed, location=location, roster=roster,
        circles=tuple(c.person_ids for c in circles_from_persons(persons)),
    )


async def _content(conn: AsyncConnection, load: InstructionLoad | None) -> str | None:
    if load is None:
        return None
    content = (await conn.execute(
        sa.select(REVISION_BLOB.c.content)
        .where(REVISION_BLOB.c.sha256 == load.content_sha256)
    )).scalar_one_or_none()
    return None if content is None else str(content)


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

