"""Asking for a platform account to be linked, again or for the first time: the public door
records who asks and the key of their browser, running Nora carries it out and answers in the same
row.

The code to scan is here only sealed to that key, while it is shown, and is cleared with it."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.metadata import METADATA

__all__ = ["ACCOUNT_RELINK", "OPEN_STATES", "Relink", "RelinkState", "SqlRelinks"]

RelinkState = Literal["asked", "showing", "joining", "linked", "other_number", "no_number",
                      "working", "failed", "closed"]
#: While it is one of these somebody waits for it.
OPEN_STATES = ("asked", "showing", "joining")
#: It ends once its page has not asked for so long, and after so long whoever looks.
_UNWATCHED = sa.text("interval '20 seconds'")
_LONGEST = sa.text("interval '10 minutes'")

ACCOUNT_RELINK = sa.Table(
    "account_relink",
    METADATA,
    sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("platform", sa.Text, nullable=False),
    sa.Column("key", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="asked"),
    sa.Column("sealed", sa.Text),
    # Whether whoever asked may choose the first account. Nora asks again whether there is none.
    sa.Column("first", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.CheckConstraint("platform = 'whatsapp'", name="account_relink_platform_check"),
    sa.CheckConstraint(
        "state IN (" + ", ".join(f"'{state}'" for state in get_args(RelinkState)) + ")",
        name="account_relink_state_check"),
    sa.CheckConstraint("sealed IS NULL OR state = 'showing'", name="account_relink_sealed_check"),
)


@dataclass(frozen=True)
class Relink:
    """`sealed` is what only the browser that asked can open."""

    id: uuid.UUID
    state: RelinkState
    key: str
    sealed: str | None
    asked_at: datetime
    #: It may bring her first account there, as far as whoever asked goes.
    first: bool = False


_C = ACCOUNT_RELINK.c
_READ = (_C.id, _C.state, _C.key, _C.sealed, _C.asked_at, _C.first)


class SqlRelinks:
    """The `account_relink` table. A failed read or write raises."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def ask_relink(
        self, id_: uuid.UUID, *, person_id: str, key: str, first: bool,
    ) -> Relink | None:
        """Record it once and end every other; None where the id is somebody else's."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(ACCOUNT_RELINK).where(
                _C.id != id_, _C.state.in_(OPEN_STATES)).values(state="closed", sealed=None))
            await conn.execute(pg_insert(ACCOUNT_RELINK).values(
                id=id_, person_id=person_id, platform="whatsapp", key=key, first=first,
            ).on_conflict_do_nothing(index_elements=[_C.id]))
            row = (await conn.execute(sa.select(*_READ).where(
                _C.id == id_, _C.person_id == person_id))).one_or_none()
        return None if row is None else Relink(*row)

    async def watch_relink(
        self, id_: uuid.UUID, *, person_id: str, everything: bool,
    ) -> Relink | None:
        """How it is, for the one who asked; being looked at is what keeps it going. One of a first
        account is only there for who holds `everything` still."""
        theirs = sa.true() if everything else ~_C.first
        async with self._engine.begin() as conn:
            row = (await conn.execute(
                sa.update(ACCOUNT_RELINK).where(
                    _C.id == id_, _C.person_id == person_id, theirs)
                .values(seen_at=sa.func.clock_timestamp()).returning(*_READ))).one_or_none()
        return None if row is None else Relink(*row)

    async def next_relink(self) -> Relink | None:
        """The one somebody waits for now, after ending those that nobody does."""
        now = sa.func.clock_timestamp()
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(ACCOUNT_RELINK).where(
                _C.state.in_(OPEN_STATES),
                sa.or_(_C.seen_at < now - _UNWATCHED, _C.asked_at < now - _LONGEST),
            ).values(state="closed", sealed=None))
            row = (await conn.execute(sa.select(*_READ).where(_C.state.in_(OPEN_STATES))
                                      .order_by(_C.asked_at.desc()).limit(1))).one_or_none()
        return None if row is None else Relink(*row)

    async def tell_relink(
        self, id_: uuid.UUID, state: RelinkState, sealed: str | None = None,
    ) -> None:
        """What became of it; one that has ended stays as it ended."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(ACCOUNT_RELINK).where(
                _C.id == id_, _C.state.in_(OPEN_STATES)).values(state=state, sealed=sealed))
