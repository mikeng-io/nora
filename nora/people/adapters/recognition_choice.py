"""The recognition choice in Postgres: one row per id that chose, read across every id of a
person, and turning off together with erasing what was learned, in one transaction."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema_recognition import PERSON_CONSENT
from nora.people.domain.recognition import ChoiceState, LearnedErasure, RecognitionChoice

_RECOGNITION = "recognition"
_C = PERSON_CONSENT.c


async def _set(conn: AsyncConnection, person_id: str, state: ChoiceState, set_by: str) -> None:
    """Store `state` for `person_id`; one already in that state keeps when it was set."""
    await conn.execute(
        pg_insert(PERSON_CONSENT)
        .values(person_id=person_id, consent=_RECOGNITION, state=state, set_by=set_by)
        .on_conflict_do_update(
            index_elements=["person_id", "consent"],
            set_={"state": state, "set_by": set_by, "set_at": sa.func.clock_timestamp()},
            where=_C.state != state,
        )
    )


class SqlRecognitionChoice:
    """People's store of the choice. `person_ids` is always a whole identity family: the
    canonical id first, then every former id."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def choices(self, person_ids: Sequence[str]) -> tuple[RecognitionChoice, ...]:
        """Every stored choice under any of `person_ids`; none means the person never chose."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(_C.person_id, _C.state, _C.set_by, _C.set_at)
                .where(_C.consent == _RECOGNITION, _C.person_id.in_(list(person_ids)))
                .order_by(_C.person_id)
            )).all()
        return tuple(RecognitionChoice(r.person_id, r.state, r.set_by, r.set_at) for r in rows)

    async def off_among(self, conn: AsyncConnection, person_ids: Sequence[str]) -> frozenset[str]:
        """Which of `person_ids` are off, in one read on the caller's connection."""
        rows = await conn.scalars(sa.select(_C.person_id).where(
            _C.consent == _RECOGNITION, _C.state == "off", _C.person_id.in_(list(person_ids)),
        ))
        return frozenset(rows)

    async def record_off(self, conn: AsyncConnection, person_id: str, *, set_by: str) -> None:
        """Record `person_id` off inside the caller's transaction, which already holds the lock."""
        await _set(conn, person_id, "off", set_by)

    async def turn_off(
        self, person_ids: Sequence[str], *, set_by: str, erasers: Sequence[LearnedErasure],
    ) -> None:
        """Record the person off and erase what every owner learned of them, all or nothing.
        Turning off again changes nothing and erases nothing more."""
        ids = tuple(person_ids)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            await _set(conn, ids[0], "off", set_by)
            for eraser in erasers:
                await eraser.erase(conn, ids, unit=None)

    async def turn_on(self, person_ids: Sequence[str], *, set_by: str) -> None:
        """Turn the person on under every id, so no former id keeps them off."""
        ids = tuple(person_ids)
        async with self._engine.begin() as conn:
            await lock_people(conn, ids)
            await _set(conn, ids[0], "on", set_by)
            await conn.execute(
                sa.update(PERSON_CONSENT)
                .where(_C.consent == _RECOGNITION, _C.state == "off", _C.person_id.in_(ids))
                .values(state="on", set_by=set_by, set_at=sa.func.clock_timestamp())
            )
