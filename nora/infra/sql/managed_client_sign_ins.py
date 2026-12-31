"""The binding store's count of how often all of a person's client sign-ins were ended."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.changes import management_notice
from nora.domain.managed import Outcome, complete
from nora.infra.sql.changes import publish
from nora.infra.sql.one_change import Joining
from nora.infra.sql.schema_managed import MANAGED_PERSON

#: Told, inside the transaction, that all of a person's client sign-ins ended.
SignInsEnded = Callable[[AsyncConnection, str], Awaitable[None]]


class SqlClientSignIns:
    """The part of `SqlBindingStore` that counts endings, inside the write that causes one."""

    _engine: Joining
    _sign_ins_ended: SignInsEnded | None

    async def _end_client_sign_ins(self, conn: AsyncConnection, person_id: str) -> None:
        await conn.execute(
            sa.update(MANAGED_PERSON).where(MANAGED_PERSON.c.person_id == person_id)
            .values(client_sign_ins_ended=MANAGED_PERSON.c.client_sign_ins_ended + 1))
        # A person merged into another has no row left to count on: their id is refused by itself.
        if self._sign_ins_ended is not None:
            await self._sign_ins_ended(conn, person_id)

    async def end_client_sign_ins(self, person_id: str) -> Outcome:
        async with self._engine.begin() as conn:
            await self._end_client_sign_ins(conn, person_id)
            return complete()

    async def client_sign_ins_ended(self, person_id: str) -> int | None:
        async with self._engine.connect() as conn:
            count: int | None = await conn.scalar(
                sa.select(MANAGED_PERSON.c.client_sign_ins_ended)
                .where(MANAGED_PERSON.c.person_id == person_id))
            return count

    async def announce_client_sign_ins(self, person_id: str) -> None:
        async with self._engine.begin() as conn:
            await publish(conn, management_notice("client-sign-ins", person=person_id))
