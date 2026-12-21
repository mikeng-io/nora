"""Read what admission checks a learned skill against: its unit's skills and its cited deeds."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_DEED,
    INTENTION_VERDICT,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.memory.domain.deeds import parse_tool_call
from nora.memory.domain.skill_admission import (
    SKILL_PART,
    DeedCall,
    DeedRecord,
    SkillInventory,
    call_addresses,
    is_ok,
)


async def skill_inventory(
    conn: AsyncConnection, unit: str, semantic_at: datetime | None,
) -> SkillInventory:
    """The unit's live learned skills by name, and when any of its skills was retired."""
    c = CLAIM.c
    at = semantic_at or sa.func.now()
    rows = (await conn.execute(sa.select(c.id, c.state, c.content, c.asserted_at).where(
        c.unit == unit, c.part == SKILL_PART, sa.or_(
            sa.and_(c.state == "live", sa.or_(c.valid_to.is_(None), c.valid_to > at),
                    ~sa.func.nora_graph_revoked(c.unit, c.id)),
            c.state == "retired",
        ),
    ))).all()
    return SkillInventory(
        tuple((row.id, str(row.content.get("name")))
              for row in rows if row.state == "live" and isinstance(row.content, dict)),
        tuple(row.asserted_at for row in rows if row.state == "retired"),
    )


async def skill_deeds(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...],
) -> Mapping[str, DeedRecord]:
    """Each cited deed that is still readable: its pass, whether it reached an achieved verdict,
    and the tool calls it folds. A deed missing here is not one admission can count."""
    if not ids:
        return {}
    d, v = GRAPH_DEED.c, INTENTION_VERDICT.c
    achieved = sa.exists(sa.select(1).where(
        v.unit == d.unit, v.ending == "achieved", visible_to_reads(INTENTION_VERDICT),
        sa.or_(v.intention_id == d.intention_id, v.witness_id == sa.any_(d["items"])),
    ))
    deeds = (await conn.execute(sa.select(
        d.graph_id, d.pass_id, d["items"], (achieved & ~d.incomplete).label("achieved"),
    ).where(
        d.unit == unit, d.graph_id.in_(ids), d.state == "live", visible_to_reads(GRAPH_DEED),
    ))).all()
    items = {item for row in deeds for item in row.items}
    calls: dict[str, DeedCall] = {}
    if items:
        o = NORA_PASS_OUTPUT.c
        for key, content in await conn.execute(sa.select(o.graph_id, o.content).where(
            o.unit == unit, o.graph_id.in_(items), o.output_kind == "tool_call",
        )):
            call = parse_tool_call(content)
            if call is None:
                continue
            urls, hosts = call_addresses(call.get("arguments"))
            calls[key] = DeedCall(str(call.get("tool") or ""), is_ok(call.get("status")),
                                  urls, hosts)
    return {
        row.graph_id: DeedRecord(
            row.graph_id, row.pass_id, bool(row.achieved),
            tuple(calls[item] for item in row.items if item in calls),
        )
        for row in deeds
    }
