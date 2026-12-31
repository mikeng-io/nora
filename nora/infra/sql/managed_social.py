"""Whether somebody's own social accounts are read, as each identity's record says."""

from __future__ import annotations

from collections.abc import Collection

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.one_change import Joining
from nora.infra.sql.schema_recognition import PERSON_CONSENT

SOCIAL = "social"
#: Who set an answer that nobody chose: it stands from the registration.
REGISTRATION = "registration"
_C = PERSON_CONSENT.c


async def first_social_choice(
    conn: AsyncConnection, person_id: str, *, reading: bool, set_by: str = REGISTRATION,
) -> None:
    """Record an id's first answer. One it already has stands."""
    await conn.execute(pg_insert(PERSON_CONSENT).values(
        person_id=person_id, consent=SOCIAL, state="on" if reading else "off", set_by=set_by,
    ).on_conflict_do_nothing())


class SqlSocialChoices:
    """The part of `SqlBindingStore` that holds the choice, under each id by itself."""

    _engine: Joining
    _reads: Joining

    async def social_choices(self, person_ids: Collection[str]) -> dict[str, bool]:
        if not person_ids:
            return {}
        async with self._reads.connect() as conn:
            rows = await conn.execute(sa.select(_C.person_id, _C.state).where(
                _C.consent == SOCIAL, _C.person_id.in_(sorted(person_ids))))
            return {row.person_id: row.state == "on" for row in rows}

    async def set_social(
        self, person_ids: Collection[str], *, reading: bool, set_by: str,
    ) -> None:
        said = pg_insert(PERSON_CONSENT).values([
            {"person_id": one, "consent": SOCIAL, "state": "on" if reading else "off",
             "set_by": set_by} for one in sorted(person_ids)])
        async with self._engine.begin() as conn:
            await conn.execute(said.on_conflict_do_update(
                index_elements=["person_id", "consent"],
                set_={"state": said.excluded.state, "set_by": said.excluded.set_by,
                      "set_at": sa.func.clock_timestamp()}))
