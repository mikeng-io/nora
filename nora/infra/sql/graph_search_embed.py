"""The queue of unembedded Cognitive Graph search rows: text, or a media item's bytes."""

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
from nora.infra.sql.embed_schedule import embed_due, failed_attempts


@dataclass(frozen=True, slots=True)
class GraphEmbeddable:
    id: str
    unit: str
    text: str
    table_name: str = ""

    kind = "graph_search"
    sha256 = None

    @property
    def embed_input(self) -> str:
        return "bytes" if self.table_name == "media_item" else "text"


async def pick(
    conn: AsyncConnection, *, limit: int, now_ms: int, units: tuple[str, ...] | None = None,
) -> list[GraphEmbeddable]:
    """Order unit-local queue heads by the existing global worker priority."""
    row = GRAPH_SEARCH.c
    identity = REGISTRY.c
    if units is None:
        units = tuple(await conn.scalars(sa.select(row.unit).distinct()))
    statement = (
        sa.select(row.graph_id, row.unit, row.embed_attempts,
                  sa.extract("epoch", identity.registered_at).label("queue_time"))
        .join(REGISTRY, (row.graph_id == identity.id) & (row.unit == identity.unit))
        .where(
            row.embedding.is_(None), embed_due(row, now_ms), identity.state == "live",
            not_revoked(),
        )
        .order_by(row.embed_attempts, identity.registered_at.desc(), row.graph_id, row.unit)
        .limit(limit)
    )
    heads: list[sa.Row[Any]] = []
    for unit in units:
        heads.extend(await conn.execute(statement.where(row.unit == unit)))
    heads.sort(key=lambda r: (r.embed_attempts, -r.queue_time, r.graph_id, r.unit))
    keys: dict[str, list[str]] = {}
    for head in heads[:limit]:
        keys.setdefault(head.unit, []).append(head.graph_id)
    texts: dict[tuple[str, str], tuple[str, str]] = {}
    for unit, ids in keys.items():
        result = await conn.execute(sa.select(row.graph_id, row.text, row.table_name).where(
            row.unit == unit, row.graph_id.in_(ids), not_revoked(),
        ))
        texts.update({(unit, row.graph_id): (row.text, row.table_name) for row in result})
    return [
        GraphEmbeddable(r.graph_id, r.unit, *texts[r.unit, r.graph_id])
        for r in heads[:limit] if (r.unit, r.graph_id) in texts
    ]


def _same_input(item: GraphEmbeddable) -> Any:
    row = GRAPH_SEARCH.c
    if item.embed_input == "bytes":
        # A media item's identity fixes its bytes; a reading changes only its text.
        return sa.and_(row.graph_id == item.id, row.unit == item.unit,
                       row.table_name == "media_item")
    return sa.and_(row.graph_id == item.id, row.unit == item.unit, row.text == item.text)


def not_revoked() -> sa.ColumnElement[bool]:
    row = GRAPH_SEARCH.c
    return ~sa.func.nora_graph_revoked(row.unit, row.graph_id)


async def lock_current(conn: AsyncConnection, item: GraphEmbeddable) -> bool:
    """Order an embedder handoff against a forget commit, then check the picked text."""
    await conn.execute(sa.select(sa.func.nora_graph_visibility_lock(item.unit, item.id)))
    return bool(await conn.scalar(sa.select(sa.exists().where(
        _same_input(item), GRAPH_SEARCH.c.embedding.is_(None), not_revoked(),
    ))))


async def store(
    conn: AsyncConnection, item: GraphEmbeddable, *, vector: list[float], model: str,
    now_ms: int,
) -> bool:
    """Keep the vector only if its text still exists."""
    result = await conn.execute(sa.update(GRAPH_SEARCH).where(
        _same_input(item), not_revoked(),
    ).values(
        embedding=vector, embedding_model=model, embedded_at=now_ms,
        embed_attempts=0, embed_error=None, embed_input=item.embed_input,
    ))
    return bool(result.rowcount)


async def failed(
    conn: AsyncConnection, item: GraphEmbeddable, *, error: str, now_ms: int, counts: bool,
) -> int:
    """Back off the current text after a failed attempt."""
    attempts = GRAPH_SEARCH.c.embed_attempts
    result = await conn.scalar(sa.update(GRAPH_SEARCH).where(
        _same_input(item), not_revoked(),
    ).values(
        embedding=None, embedding_model=None, embedded_at=now_ms,
        embed_attempts=failed_attempts(attempts, counts=counts), embed_error=error[:80],
        embed_input=item.embed_input,
    ).returning(attempts))
    return int(result or 0)


async def clear_other_models(conn: AsyncConnection, *, keep_model: str) -> int:
    """Return differently fingerprinted vectors to the queue."""
    row = GRAPH_SEARCH.c
    result = await conn.execute(sa.update(GRAPH_SEARCH).where(
        row.embedding.is_not(None), row.embedding_model.is_distinct_from(keep_model),
    ).values(
        embedding=None, embedding_model=None, embedded_at=None,
        embed_attempts=0, embed_error=None, embed_input=None,
    ))
    return int(result.rowcount or 0)
