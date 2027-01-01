"""Asking for a setting to be changed: the public door, which holds no credential to check one with,
records who asks for what; running Nora carries it out and answers in the same row."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema_managed import SETTING_REQUEST
from nora.infra.sql.settings import Value

#: `undone`: nobody took it in time, or it broke before anything was stored.
RequestState = Literal["asked", "taken", "complete", "refused", "denied", "undone"]
#: One that nobody took for so long is never carried out, so that it can't surprise anybody later
#: (`nora_end_late_setting_request` in the database holds the same time, for the door),
#: and one that was taken is tried again for no longer than this.
_WAITS, _LONGEST = sa.text("interval '30 seconds'"), sa.text("interval '2 minutes'")


@dataclass(frozen=True)
class Refusal:
    """`why` is a word of `nora.app.settings.Why` or `conflict`, `names` the settings it is about,
    `rule` the broken rule by language, `current` what is set now where that moved."""

    why: str
    names: tuple[str, ...] = ()
    rule: Mapping[str, str] | None = None
    current: Value | None = None


@dataclass(frozen=True)
class SettingRequest:
    """`value` None sets it back; `seen` None says that nothing was set."""

    person_id: str
    id: uuid.UUID
    name: str
    value: Value | None
    seen: Value | None
    state: RequestState
    refusal: Refusal | None
    asked_at: datetime
    #: Whether it is too old to be carried out now.
    late: bool = False


_C = SETTING_REQUEST.c
_READ = (_C.person_id, _C.id, _C.name, _C.value, _C.seen, _C.state, _C.refusal, _C.asked_at,
         (_C.asked_at < sa.func.clock_timestamp() - _LONGEST).label("late"))
_OPEN = _C.state.in_(("asked", "taken"))
_LATE = sa.and_(_C.state == "asked", _C.asked_at < sa.func.clock_timestamp() - _WAITS)


def _request(row: Any) -> SettingRequest:
    refusal: Mapping[str, Any] | None = row.refusal
    return SettingRequest(
        row.person_id, row.id, row.name, row.value, row.seen, row.state,
        None if refusal is None else Refusal(
            refusal["why"], tuple(refusal["names"]), refusal["rule"], refusal["current"]),
        row.asked_at, row.late)


class SqlSettingRequests:
    """The `setting_request` table. A failed read or write raises."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def ask_setting(
        self, id_: uuid.UUID, *, person_id: str, name: str, value: Value | None,
        seen: Value | None,
    ) -> SettingRequest:
        """Record it once and give back what stands under this person's id, which is another
        request where the id was used for one."""
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(SETTING_REQUEST).values(
                person_id=person_id, id=id_, name=name, value=value, seen=seen,
            ).on_conflict_do_nothing(index_elements=[_C.person_id, _C.id]))
        found = await self.setting_request(id_, person_id=person_id)
        if found is None:
            raise RuntimeError("a recorded request is gone")
        return found

    async def setting_request(
        self, id_: uuid.UUID, *, person_id: str,
    ) -> SettingRequest | None:
        """One of this person's own, ended now where nobody took it in time."""
        mine = (_C.id == id_, _C.person_id == person_id)
        async with self._engine.begin() as conn:
            # The door may not change a request: the function ends this one, and only where late.
            await conn.execute(sa.select(
                sa.func.nora_end_late_setting_request(person_id, id_)))
            row = (await conn.execute(sa.select(*_READ).where(*mine))).one_or_none()
        return None if row is None else _request(row)

    async def take_request(self) -> SettingRequest | None:
        """The oldest that waits, else one that was taken before and never answered: carrying it out
        twice changes nothing more. None also where the door ended it in this very moment."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(SETTING_REQUEST).where(_LATE).values(state="undone"))
            oldest = sa.select(_C.person_id, _C.id).where(_OPEN).order_by(
                _C.state == "taken", _C.asked_at).limit(1)
            row = (await conn.execute(
                sa.update(SETTING_REQUEST).where(
                    sa.tuple_(_C.person_id, _C.id).in_(oldest), _OPEN)
                .values(state="taken").returning(*_READ))).one_or_none()
        return None if row is None else _request(row)

    async def answer_request(
        self, asked: SettingRequest, state: RequestState, refusal: Refusal | None = None,
    ) -> None:
        """What became of it."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(SETTING_REQUEST).where(
                _C.id == asked.id, _C.person_id == asked.person_id, _C.state == "taken",
            ).values(state=state, refusal=None if refusal is None else asdict(refusal)))
