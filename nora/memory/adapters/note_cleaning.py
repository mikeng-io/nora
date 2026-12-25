"""The notes that begin with a header their writer copied from what she read, and their cleaning.

A note is cleaned where it stands: it says the same as before, so it is no new version of it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.memory.domain.row_header import without_row_header

_TABLES: Mapping[str, sa.Table] = {"claim": CLAIM, "intention": INTENTION}
_WORDS = ("content", "title", "summary")


@dataclass(frozen=True, slots=True)
class HeadedNote:
    """A note and its fields that begin with a header: as they are, and without it."""

    kind: str
    unit: str
    id: str
    had: Mapping[str, Any]
    cleaned: Mapping[str, Any]


def _cleaned(value: object) -> object:
    if isinstance(value, str):
        return without_row_header(value)
    if isinstance(value, Mapping) and isinstance(value.get("text"), str):
        return {**value, "text": without_row_header(value["text"])}
    return value


class SqlHeadedNotes:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def headed(self) -> Sequence[HeadedNote]:
        found = []
        async with self._engine.connect() as conn:
            for kind, table in _TABLES.items():
                words = [table.c[name] for name in _WORDS if name in table.c]
                rows = (await conn.execute(sa.select(table.c.unit, table.c.id, *words).where(
                    visible_to_reads(table)).order_by(table.c.unit, table.c.id))).mappings()
                for row in rows:
                    new = {word.name: _cleaned(row[word.name]) for word in words}
                    changed = {name for name, said in new.items() if said != row[name]}
                    if changed:
                        found.append(HeadedNote(
                            kind, row["unit"], row["id"], {n: row[n] for n in changed},
                            {n: new[n] for n in changed}))
        return tuple(found)

    async def put(
        self, kind: str, unit: str, id_: str, was: Mapping[str, Any], words: Mapping[str, Any],
    ) -> bool:
        """Write these words over the ones it `was`. False when it says something else by now."""
        table = _TABLES[kind]
        async with self._engine.begin() as conn:
            await lock_claim_unit(conn, unit)
            row = (await conn.execute(sa.select(*(table.c[name] for name in was)).where(
                table.c.unit == unit, table.c.id == id_, visible_to_reads(table),
            ).with_for_update())).mappings().one_or_none()
            if row is None or dict(row) != dict(was):
                return False
            await conn.execute(sa.update(table).where(
                table.c.unit == unit, table.c.id == id_).values(**words))
        return True
