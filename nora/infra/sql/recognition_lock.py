"""The one lock a person's recognition state is changed under: turning off, storing references
and leaving a unit each take it for every id of the person, so none interleaves with another."""

from __future__ import annotations

from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

_NAMESPACE = "face_recognition:"


async def lock_people(conn: AsyncConnection, person_ids: Iterable[str]) -> None:
    """Take the transaction lock of each id, always in one order, so two holders never wait on
    each other in a cycle."""
    for person_id in sorted(set(person_ids)):
        await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
            sa.func.hashtextextended(_NAMESPACE + person_id, 0))))
