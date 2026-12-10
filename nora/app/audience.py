"""The audience presence is read through (a room's location setting, its
roster, the circles), recorded as it changes: settings and circles in
`config_revision`, the roster in `room_roster` (`RecordingRoster`).
`audience_at` reads them as of τ; a part with no record is unavailable,
never today's value."""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeVar

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.agent.whereis import circles_from_persons
from nora.domain.ports import Roster, RosterSource
from nora.infra.sql.room_roster import SqlRoomRosterStore, canonical_members
from nora.infra.sql.schema import REVISION_BLOB
from nora.infra.sql.snapshot_at import InstructionLoad, in_force
from nora.obs.metrics import Metrics
from nora.persons import Persons, load_persons
from nora.policy import Policy, load_policy

log = logging.getLogger("nora.app.audience")

__all__ = ["RecordedAudience", "RecordingRoster", "audience_at", "record_rosters"]

T = TypeVar("T")


class RecordingRoster:
    """A `RosterSource` recording each membership that differs from the room's
    last recorded one. The read returns unchanged; a failed write is counted
    (`kind="roster"`) and retried on the room's next read."""

    def __init__(
        self, source: RosterSource, *, store: SqlRoomRosterStore, metrics: Metrics,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.platform = source.platform
        self.source = source
        self._store = store
        self._metrics = metrics
        self._clock = clock
        self._recorded: dict[str, object] = {}

    async def roster(self, *, conversation_id: str) -> Roster:
        roster = await self.source.roster(conversation_id=conversation_id)
        state = canonical_members(roster.members) if roster.available else None
        if conversation_id in self._recorded and self._recorded[conversation_id] == state:
            return roster
        try:
            await self._store.record(
                platform=self.platform, conversation_id=conversation_id,
                roster=roster, observed_at=self._clock(),
            )
        except Exception:  # never load-bearing: counted, logged, retried next read
            log.exception("roster_record_failed platform=%s", self.platform)
            self._metrics.inc("nora_revision_record_failures_total", kind="roster")
        else:
            self._recorded[conversation_id] = state
        return roster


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
    Circles are identity.toml's; a room only a whole-server entry admits is
    unavailable, because the channel directory is not recorded."""
    missing: list[str] = []
    async with engine.connect() as conn:
        forced = await in_force(conn, at)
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

