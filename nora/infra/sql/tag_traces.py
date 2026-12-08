"""`SqlTagTraceStore` — write-once archival retention for `TagTrace`.

`__init__(self, engine: AsyncEngine)` and nothing else, matching
`SqlNoteStore`'s contract-suite affordance: no config, no
clock, no metrics. `created_at` arrives on the `TagTrace` itself, not on this
constructor.

**`transcript` needs its own (de)serialisation, not a bare `row.__dict__`.**
`TranscriptRow.delivery_status` is a `DeliveryStatus` Enum member, not a JSON
primitive — writing it verbatim into a JSONB column either fails the encode
outright or hands back a bare string on
read where `TagTrace.transcript` promises `TranscriptRow`s with a real Enum.
`_row_to_json`/`_json_to_row` are the one place that conversion happens, so
`save` and `recent` cannot drift into disagreeing about the shape.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.lineage import ROW, Lineage, unresolved
from nora.domain.models import DeliveryStatus, RowEdit, RowReactions, TranscriptRow
from nora.domain.note_body import NoteBodyError
from nora.domain.tag_trace import (
    FactItem,
    TagTrace,
    TurnFacts,
)
from nora.domain.turn_record import (
    DisclosureRequirement,
    cited_turn_lineage,
    turn_handles_in,
)
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.schema import TAG_TRACE

TURN_FACTS_SQL = """
    WITH blocks AS MATERIALIZED (
        SELECT t.id AS trace_row_id, t.turn_id, t.tag_id,
               t.occasion, t.created_at, t.requirements,
               c.block, m.m_idx, c.b_idx
        FROM tag_trace t,
             LATERAL jsonb_array_elements(t.messages)
                WITH ORDINALITY m(msg, m_idx),
             LATERAL jsonb_array_elements(
                CASE WHEN jsonb_typeof(m.msg->'content') = 'array'
                     THEN m.msg->'content' ELSE '[]'::jsonb END
             ) WITH ORDINALITY c(block, b_idx)
        WHERE t.unit = :unit
          AND (c.block ? 'toolUse' OR c.block ? 'toolResult')
    ), turns AS (
        SELECT trace_row_id, turn_id, tag_id, occasion, created_at, requirements,
               jsonb_agg(
                   jsonb_build_object('use', block->'toolUse', 'm_idx', m_idx, 'b_idx', b_idx)
                   ORDER BY m_idx, b_idx
               ) FILTER (WHERE block ? 'toolUse'
                         AND block->'toolUse'->>'name' = ANY(:names)) AS uses,
               jsonb_object_agg(
                   block->'toolResult'->>'toolUseId', block->'toolResult'
                   ORDER BY m_idx, b_idx
               ) FILTER (WHERE block->'toolResult'->>'toolUseId' IS NOT NULL) AS results
        FROM blocks
        GROUP BY trace_row_id, turn_id, tag_id, occasion, created_at, requirements
    ), uses AS (
        SELECT t.turn_id, t.tag_id, t.occasion, t.created_at, t.requirements,
               c.call->'use'->>'name' AS name,
               c.call->'use'->>'toolUseId' AS call_id,
               CASE WHEN jsonb_typeof(c.call->'use'->'input') = 'object'
                    THEN c.call->'use'->'input' ELSE '{}'::jsonb END AS arguments,
               (c.call->>'m_idx')::bigint AS m_idx,
               (c.call->>'b_idx')::bigint AS b_idx,
               t.results->(c.call->'use'->>'toolUseId') AS result
        FROM turns t,
             LATERAL jsonb_array_elements(COALESCE(t.uses, '[]'::jsonb)) c(call)
    ), paired AS (
        SELECT u.*, COALESCE(p.result_status, 'unknown') AS raw_status
        FROM uses u
        LEFT JOIN LATERAL (
            SELECT CASE
                WHEN jsonb_typeof(c.block->'json') = 'object'
                    THEN c.block->'json'->>'status'
                WHEN jsonb_typeof(c.block->'text') = 'string'
                    AND pg_input_is_valid(c.block->>'text', 'jsonb')
                    THEN (c.block->>'text')::jsonb->>'status'
                ELSE 'unknown'
            END AS result_status
            FROM jsonb_array_elements(
                CASE WHEN jsonb_typeof(u.result->'content') = 'array'
                     THEN u.result->'content' ELSE '[]'::jsonb END
            ) WITH ORDINALITY c(block, idx)
            WHERE jsonb_typeof(c.block->'json') = 'object'
               OR jsonb_typeof(c.block->'text') = 'string'
            ORDER BY c.idx
            LIMIT 1
        ) p ON true
    ), identities AS (
        SELECT p.*,
               (COALESCE(arguments->>'subject', '') <> ''
                AND COALESCE(arguments->>'action', '') <> '') AS named
        FROM paired p
    ), keyed AS (
        SELECT i.*,
               CASE WHEN named THEN 'subject' ELSE 'call' END AS key_kind,
               CASE WHEN named THEN arguments->>'subject' ELSE tag_id END AS key_subject,
               CASE WHEN named THEN COALESCE(arguments->>'action', '')
                    ELSE call_id END AS key_action,
               CASE WHEN raw_status IN ('ok', 'unresolved', 'refused', 'unavailable')
                    THEN raw_status ELSE 'unknown' END AS result_status
        FROM identities i
    ), latest AS (
        SELECT DISTINCT ON (name, key_kind, key_subject, key_action) *
        FROM keyed
        ORDER BY name, key_kind, key_subject, key_action,
                 created_at DESC, turn_id DESC NULLS LAST, m_idx DESC, b_idx DESC
    ), open_facts AS (
        SELECT *, 'open' AS bucket FROM latest
        WHERE result_status <> 'ok'
        ORDER BY created_at DESC, turn_id DESC NULLS LAST, m_idx DESC, b_idx DESC
        LIMIT :open_limit
    )
    SELECT * FROM open_facts
"""


async def body_turn_lineage(
    conn: AsyncConnection, *, body: str, unit: str, strict: bool = True,
) -> Lineage:
    lineage = Lineage()
    for handle in sorted(turn_handles_in(body)):
        row = (await conn.execute(sa.select(TAG_TRACE).where(
            TAG_TRACE.c.turn_id == int(handle[1:]), TAG_TRACE.c.unit == unit,
        ))).first()
        try:
            reached = cited_turn_lineage(
                SqlTagTraceStore._trace(row) if row is not None else None, unit=unit,
            )
        except NoteBodyError:
            if strict:
                raise
            reached = Lineage.of({ROW: (unresolved(None),)})
        lineage = lineage.union(reached)
    return lineage


def _row_to_json(row: TranscriptRow) -> dict[str, Any]:
    d = dict(row.__dict__)
    d["delivery_status"] = row.delivery_status.value
    # An EDITED row carries a `RowEdit` — a dataclass, not a JSON primitive,
    # like `delivery_status`'s Enum. Left in, it would fail the JSONB encode
    # for every tag whose window held an edited message, and the save is
    # spawned, so the trace would vanish with only a log line.
    d["edit"] = dataclasses.asdict(row.edit) if row.edit is not None else None
    # `RowReactions` is a dataclass too — same JSONB reason as `edit`.
    d["reactions"] = (
        dataclasses.asdict(row.reactions) if row.reactions is not None else None
    )
    return d


def _json_to_row(d: dict[str, Any]) -> TranscriptRow:
    d = dict(d)
    d["delivery_status"] = DeliveryStatus(d["delivery_status"])
    edit = d.get("edit")
    d["edit"] = RowEdit(**edit) if isinstance(edit, dict) else None
    reactions = d.get("reactions")
    if isinstance(reactions, dict):
        reactions["counts"] = tuple(
            (str(emoji), int(n)) for emoji, n in reactions.get("counts", ())
        )
        d["reactions"] = RowReactions(**reactions)
    else:
        d["reactions"] = None
    d["mention_persons"] = tuple(d.get("mention_persons", ()))
    return TranscriptRow(**d)


class SqlTagTraceStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def save(self, trace: TagTrace) -> None:
        async with self._engine.begin() as conn:
            created_at, started_at = trace.created_at, trace.started_at
            if (now := sql_clock(conn, None)) is not None:
                created_at = int(now.timestamp() * 1000)
                if started_at is not None:
                    started_at = created_at - (trace.created_at - started_at)
            await conn.execute(sa.insert(TAG_TRACE).values(
                id=str(uuid4()),
                tag_id=trace.tag_id,
                conversation_id=trace.conversation_id,
                messages=list(trace.messages),
                transcript=[_row_to_json(row) for row in trace.transcript],
                outcome=trace.outcome,
                created_at=created_at,
                started_at=started_at,
                occasion=trace.occasion, platform=trace.platform, unit=trace.unit,
                bound_rooms=list(trace.bound_rooms), requirements=trace.requirements,
                sent_message_ids=list(trace.sent_message_ids),
            ))

    async def recent(
        self, *, conversation_id: str, limit: int,
    ) -> tuple[TagTrace, ...]:
        """Newest-first within `conversation_id`, matching
        `idx_tag_trace_conversation_created`'s own column order — the same
        never-negative-`LIMIT` clamp every capped read in this package
        applies, since a negative `LIMIT` errors outright in Postgres rather
        than answering `()`."""
        if limit <= 0:
            return ()
        stmt = (
            sa.select(TAG_TRACE)
            .where(TAG_TRACE.c.conversation_id == conversation_id)
            .order_by(TAG_TRACE.c.created_at.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return tuple(self._trace(r) for r in rows)

    async def turn_facts(
        self, *, unit: str, tool_names: Sequence[str],
        open_cap: int = 200,
    ) -> TurnFacts:
        """Reduce current identities in SQL before bounding transferred items."""
        if not tool_names:
            return TurnFacts()
        open_cap = max(0, open_cap)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.text(TURN_FACTS_SQL), {
                "unit": unit, "names": tuple(tool_names),
                "open_limit": open_cap + 1,
            })).all()
        buckets: dict[str, list[FactItem]] = {"open": []}
        for r in rows:
            buckets[r.bucket].append(FactItem(
                name=r.name, call_id=r.call_id, arguments=r.arguments,
                result=r.result,
                requirements=tuple(
                    DisclosureRequirement.from_json(req)
                    for req in (r.requirements or {}).get(r.call_id, ())
                ),
                turn_id=r.turn_id,
                handle=f"t{r.turn_id}" if r.turn_id is not None else None,
                tag_id=r.tag_id, occasion=r.occasion, created_at=r.created_at,
                ordinal=(r.created_at, r.turn_id or 0, r.m_idx, r.b_idx),
            ))
        return TurnFacts(
            open_items=tuple(buckets["open"][:open_cap]),
            capped=len(buckets["open"]) > open_cap,
        )

    @staticmethod
    def _trace(r: Any) -> TagTrace:
        return TagTrace(
                tag_id=r.tag_id,
                conversation_id=r.conversation_id,
                messages=tuple(r.messages),
                transcript=tuple(_json_to_row(row) for row in r.transcript),
                outcome=r.outcome,
                created_at=r.created_at,
                started_at=r.started_at,
                occasion=r.occasion, platform=r.platform, unit=r.unit,
                bound_rooms=tuple(r.bound_rooms), requirements=r.requirements,
                sent_message_ids=tuple(r.sent_message_ids), turn_id=r.turn_id,
            )

    async def get(self, *, turn_id: int, unit: str) -> TagTrace | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(TAG_TRACE).where(
                TAG_TRACE.c.turn_id == turn_id, TAG_TRACE.c.unit == unit,
            ))).first()
        return self._trace(row) if row is not None else None

    async def by_tag(self, *, tag_id: str) -> TagTrace | None:
        """The newest saved Record carrying `tag_id`, or `None`.

        `save` is fire-and-forget (`None`, and the frozen trace never learns
        its `turn_id`); anything that must cite the saved Record's identity —
        `turn(t<turn_id>)` — reads it back here rather than trusting the
        in-memory object it just handed `save`.
        """
        async with self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(TAG_TRACE)
                .where(TAG_TRACE.c.tag_id == tag_id)
                .order_by(TAG_TRACE.c.created_at.desc(),
                          TAG_TRACE.c.turn_id.desc())
                .limit(1)
            )).first()
        return self._trace(row) if row is not None else None
