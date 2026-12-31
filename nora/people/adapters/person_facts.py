"""The first social choices in Postgres, for the taking over of what the sign-in service held."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.managed_social import REGISTRATION, SOCIAL, first_social_choice
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_OPERATION, MANAGED_PERSON
from nora.infra.sql.schema_recognition import PERSON_CONSENT
from nora.people.app.social_choice import SOCIAL_READING_KINDS, TURN_ON_SOCIAL_READING

_C, _O = PERSON_CONSENT.c, MANAGED_OPERATION.c


class SqlChoiceRecord:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def unanswered(self) -> frozenset[str]:
        async with self._engine.connect() as conn:
            ids = set(await conn.scalars(sa.select(MANAGED_PERSON.c.person_id)))
            ids |= set(await conn.scalars(sa.select(MANAGED_ALIAS.c.former_person_id)))
            # Last, because whoever is registered meanwhile has a choice from the start.
            return frozenset(ids - set(await conn.scalars(
                sa.select(_C.person_id).where(_C.consent == SOCIAL))))

    async def record(self, person_id: str, *, reading: bool, set_by: str | None) -> None:
        async with self._engine.begin() as conn:
            await first_social_choice(
                conn, person_id, reading=reading, set_by=set_by or REGISTRATION)

    async def take_later(self) -> int:
        """An older Nora, run again after this one, writes a choice to the sign-in service alone,
        but journals it here. Whoever wrote the choice here did so before the journal closed."""
        actor = _O.snapshot["actor"].astext
        said = (
            sa.select(
                actor.label("actor"), _O.updated_at.label("at"),
                sa.case((_O.kind == TURN_ON_SOCIAL_READING, "on"), else_="off").label("state"))
            .where(_O.kind.in_(SOCIAL_READING_KINDS), _O.outcome == "complete",
                   actor.is_not(None))
            .order_by(actor, _O.updated_at.desc())
            .ext(pg.distinct_on(actor))
        ).subquery()
        async with self._engine.begin() as conn:
            taken = await conn.execute(
                sa.update(PERSON_CONSENT)
                .where(_C.consent == SOCIAL, _C.person_id == said.c.actor,
                       _C.state != said.c.state, _C.set_at < said.c.at)
                .values(state=said.c.state, set_by=said.c.actor, set_at=said.c.at))
            return int(taken.rowcount)
