"""Read participation evidence without writes. Refusals come from weaker, separately supplied
counter deltas."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa

from nora.domain.participation_measures import (
    Measure,
    Refusal,
    Spoke,
    Tag,
    expiry_without_action,
    holding_refusals,
    ignored,
    overrides,
)
from nora.infra.sql import create_readonly_sql_engine
from nora.infra.sql.schema import DECISION_LOG, MESSAGES, NOTE

__all__ = ["SPOKE_JOIN_TOLERANCE_MS", "GatheredRows", "gather", "measure", "pair_spoke"]

# Look back only because decisions follow sends and later messages belong to other turns. Allow 120
# s for slow delivery in the same millisecond units as both tables.
SPOKE_JOIN_TOLERANCE_MS = 120_000


@dataclass(frozen=True, slots=True)
class _Note:
    id: str
    established_in: str
    created_at: int
    anchor_date: int | None
    retired_at: int | None


@dataclass(frozen=True, slots=True)
class _Decision:
    note_id: str | None
    verdict: str


@dataclass(frozen=True, slots=True)
class _Message:
    id: str
    conversation_id: str
    ts: int
    quoted_ts: int | None


@dataclass(frozen=True, slots=True)
class GatheredRows:
    """Keep inputs separate so callers can rerun measures with different thresholds."""

    notes: tuple[_Note, ...]
    reminds: tuple[_Decision, ...]
    tags: tuple[Tag, ...]
    spoke: tuple[Spoke, ...]
    human_messages: tuple[_Message, ...]


def pair_spoke(
    decisions: Sequence[tuple[str, int]],
    nora_messages: Sequence[tuple[str, int]],
    *,
    tolerance: int = SPOKE_JOIN_TOLERANCE_MS,
) -> tuple[Spoke, ...]:
    """Use message timestamps because quotes match them exactly. Skip unmatched decisions to avoid
    fabricating ignored replies."""
    by_room: dict[str, list[int]] = {}
    for room, ts in nora_messages:
        by_room.setdefault(room, []).append(ts)
    for tss in by_room.values():
        tss.sort()

    out: list[Spoke] = []
    for room, decided_at in decisions:
        candidates = [
            ts for ts in by_room.get(room, ())
            if decided_at - tolerance <= ts <= decided_at
        ]
        if candidates:
            out.append(Spoke(conversation_id=room, at=candidates[-1]))
    return tuple(out)


async def gather(url: str, *, since: int) -> GatheredRows:
    """Read from an epoch-millisecond bound matching both decision and message timestamps. Notes
    are read without the bound: an old note can pass its anchor inside this window."""
    engine = create_readonly_sql_engine(url)
    try:
        async with engine.connect() as conn:
            notes = tuple(
                _Note(r.id, r.established_in, r.created_at, r.anchor_date, r.retired_at)
                for r in (await conn.execute(sa.select(
                    NOTE.c.id, NOTE.c.established_in, NOTE.c.created_at,
                    NOTE.c.anchor_date, NOTE.c.retired_at,
                ))).all()
            )
            decisions = (await conn.execute(
                sa.select(
                    DECISION_LOG.c.writer, DECISION_LOG.c.conversation_id,
                    DECISION_LOG.c.note_id, DECISION_LOG.c.verdict, DECISION_LOG.c.ts,
                ).where(DECISION_LOG.c.ts >= since).order_by(DECISION_LOG.c.ts)
            )).all()
            messages = (await conn.execute(
                sa.select(
                    MESSAGES.c.id, MESSAGES.c.conversation_id, MESSAGES.c.ts,
                    MESSAGES.c.quoted_ts, MESSAGES.c.is_nora,
                ).where(
                    MESSAGES.c.ts >= since, MESSAGES.c.hidden_at.is_(None),
                ).order_by(MESSAGES.c.ts)
            )).all()
    finally:
        await engine.dispose()

    return GatheredRows(
        notes=notes,
        reminds=tuple(
            _Decision(r.note_id, r.verdict) for r in decisions
            if r.writer == "proactive_decide"
        ),
        tags=tuple(
            Tag(r.conversation_id, r.ts) for r in decisions if r.writer == "tag"
        ),
        spoke=pair_spoke(
            [(r.conversation_id, r.ts) for r in decisions
             if r.writer == "participation" and r.verdict == "spoke"],
            [(m.conversation_id, m.ts) for m in messages if m.is_nora],
        ),
        human_messages=tuple(
            _Message(m.id, m.conversation_id, m.ts, m.quoted_ts)
            for m in messages if not m.is_nora
        ),
    )


def measure(
    rows: GatheredRows, refusals: Sequence[Refusal], *, now: int,
) -> tuple[Measure, ...]:
    """The four, in a fixed order.

    Returned as a tuple rather than a dict so the order is explicit and a
    reader never has to sort.
    """
    return (
        expiry_without_action(rows.notes, rows.reminds, now=now),
        holding_refusals(refusals, rows.notes),
        overrides(refusals, rows.tags),
        ignored(rows.spoke, rows.human_messages, tags=rows.tags),
    )
