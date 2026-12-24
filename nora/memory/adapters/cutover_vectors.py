"""Give the settled result the finished copy's search vectors, so search starts whole.

A vector depends on its model and its input only. It is copied when the configured model made it for
the same graph id in the same unit from the same input: the indexed text or, for a media item, the
file its digest names. The release's embedding worker makes every other one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, MEDIA_ITEM
from nora.infra.sql.graph_search_embed import not_revoked
from nora.memory.adapters.cutover_import import _pair_social_copies

#: Rows held at a time. A vector is about 20 kB as text, so a page is about 10 MB.
_PAGE = 500


@dataclass(frozen=True, slots=True)
class VectorSource:
    """The finished copy, which is only read, and the fingerprint of the configured model."""

    finished: AsyncEngine
    model: str


async def copy_vectors(engine: AsyncEngine, source: VectorSource) -> Mapping[str, int]:
    """Count the vectors `copied`, and by reason the result's rows left for the worker."""
    counts: Counter[str] = Counter({"copied": 0})
    async with source.finished.connect() as finished:
        async with engine.connect() as conn:
            pairs = await _pair_social_copies(finished, conn)
        original = {(unit, new): old for (unit, old), new in pairs.items()}
        last = ("", "")
        while True:
            async with engine.begin() as conn:
                page = await _unembedded(conn, last)
                if not page:
                    return dict(counts)
                last = (page[-1].unit, page[-1].graph_id)
                keys = {
                    (row.unit, row.graph_id):
                        (row.unit, original.get((row.unit, row.graph_id), row.graph_id))
                    for row in page
                }
                held = await _finished_rows(finished, list(keys.values()))
                copies = []
                for row in page:
                    found = held.get(keys[row.unit, row.graph_id])
                    reason = _reason(row, found, source.model)
                    counts[reason] += 1
                    if reason == "copied":
                        copies.append((row, found))
                await _store(conn, copies, source.model)


def _input() -> tuple[sa.ColumnElement[Any], ...]:
    """What a search row's vector stands for: its text, or its media item's file."""
    s, m = GRAPH_SEARCH.c, MEDIA_ITEM.c
    file = sa.select(m.sha256).where(m.unit == s.unit, m.graph_id == s.graph_id).scalar_subquery()
    media = sa.func.coalesce(s.table_name == "media_item", sa.false())
    return s.unit, s.graph_id, s.text, media.label("media"), sa.case((media, file)).label("file")


async def _unembedded(conn: AsyncConnection, after: tuple[str, str]) -> list[sa.Row[Any]]:
    s = GRAPH_SEARCH.c
    return list(await conn.execute(sa.select(*_input(), (~not_revoked()).label("revoked")).where(
        s.embedding.is_(None), sa.tuple_(s.unit, s.graph_id) > sa.tuple_(*map(sa.literal, after)),
    ).order_by(s.unit, s.graph_id).limit(_PAGE)))


async def _finished_rows(
    conn: AsyncConnection, keys: list[tuple[str, str]],
) -> dict[tuple[str, str], sa.Row[Any]]:
    s = GRAPH_SEARCH.c
    rows = await conn.execute(sa.select(
        *_input(), sa.cast(s.embedding, sa.Text).label("vector"), s.embedding_model,
        s.embedded_at, s.embed_input,
    ).where(sa.tuple_(s.unit, s.graph_id).in_(keys)))
    return {(row.unit, row.graph_id): row for row in rows}


def _reason(row: sa.Row[Any], found: sa.Row[Any] | None, model: str) -> str:
    if row.revoked:
        return "withdrawn"
    if found is None:
        return "not_in_finished_copy"
    if found.vector is None:
        return "no_vector"
    if found.embedding_model != model:
        return "other_model"
    same = (
        found.media and row.file is not None and found.file == row.file
        if row.media else not found.media and found.text == row.text
    )
    # A vector of a media item's words, from before its file was read, is no vector of the file.
    if not same or found.embed_input != ("bytes" if row.media else "text"):
        return "other_input"
    return "copied"


async def _store(
    conn: AsyncConnection, copies: list[tuple[sa.Row[Any], Any]], model: str,
) -> None:
    if not copies:
        return
    s = GRAPH_SEARCH.c

    def column(name: str, values: list[Any], type_: type[sa.types.TypeEngine[Any]]) -> Any:
        return sa.func.unnest(sa.literal(values, type_=pg.ARRAY(type_))).label(name)

    new = sa.select(
        column("unit", [row.unit for row, _ in copies], sa.Text),
        column("graph_id", [row.graph_id for row, _ in copies], sa.Text),
        column("vector", [found.vector for _, found in copies], sa.Text),
        column("embedded_at", [found.embedded_at for _, found in copies], sa.BigInteger),
        column("embed_input", [found.embed_input for _, found in copies], sa.Text),
    ).subquery().c
    await conn.execute(sa.update(GRAPH_SEARCH).where(
        s.unit == new.unit, s.graph_id == new.graph_id,
    ).values(
        embedding=sa.cast(new.vector, HALFVEC(s.embedding.type.dim)), embedding_model=model,
        embedded_at=new.embedded_at, embed_attempts=0, embed_error=None,
        embed_input=new.embed_input,
    ))
