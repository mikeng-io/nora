"""Read what admission checks a learned skill against: its unit's skills and its cited deeds."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_DEED,
    INTENTION,
    INTENTION_VERDICT,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MESSAGES, TAG_TRACE
from nora.memory.domain.deeds import parse_tool_call
from nora.memory.domain.skill_admission import (
    SKILL_PART,
    SKILLS_TOOL,
    DeedCall,
    DeedRecord,
    SkillInventory,
    call_addresses,
    is_ok,
    skill_content,
)

#: How long an answer must stand without a member replying to it before it counts as having worked.
STANDING = timedelta(days=1)

Standing = Literal["none", "corrected", "young", "stood"]


async def answer_standing(
    conn: AsyncConnection, unit: str, pass_id: str, request_item: str | None,
    deed_at: datetime, now: datetime,
) -> Standing:
    """How the answer a pass gave to a member's request stands. `none`: the pass started from no
    member's message, or its turn recorded no message of Nora's. `corrected`: a member replied to
    that answer within a day, which code cannot tell from a correction, so it counts as one.
    `young`: not yet a day old and not replied to. `stood`: a day passed with no reply."""
    if request_item is None:
        return "none"
    m = MESSAGES.c
    asked = await conn.scalar(sa.select(sa.exists().where(
        m.unit == unit, m.graph_id == request_item, m.is_nora == 0, m.person_id.is_not(None),
        visible_to_reads(MESSAGES),
    )))
    sent = [i for ids in await conn.scalars(sa.select(TAG_TRACE.c.sent_message_ids).where(
        TAG_TRACE.c.tag_id == pass_id,
    )) for i in ids]
    answers = (await conn.execute(sa.select(m.platform, m.conversation_id, m.ts).where(
        m.unit == unit, m.id.in_(sent), m.is_nora == 1, visible_to_reads(MESSAGES),
    ))).all() if asked and sent else []
    if not answers:
        return "none"
    window = int(STANDING.total_seconds() * 1000)
    replied = await conn.scalar(sa.select(sa.exists().where(
        m.unit == unit, m.is_nora == 0, visible_to_reads(MESSAGES), sa.or_(*(
            sa.and_(m.platform == a.platform, m.conversation_id == a.conversation_id,
                    m.quoted_ts == a.ts, m.ts <= a.ts + window) for a in answers
        )),
    )))
    if replied:
        return "corrected"
    return "stood" if now - deed_at >= STANDING else "young"


async def skill_inventory(
    conn: AsyncConnection, unit: str, semantic_at: datetime | None,
) -> SkillInventory:
    """The unit's live learned skills by name and tools; when the operator retired one, which no
    skill is relearned from older evidence; and when a pass retired one, by its name."""
    c = CLAIM.c
    at = semantic_at or sa.func.now()
    operator = sa.and_(c.writer == "operator", c.occasion == "operator").label("operator")
    rows = (await conn.execute(sa.select(
        c.id, c.state, c.content, c.asserted_at, operator,
    ).where(
        c.unit == unit, c.part == SKILL_PART, sa.or_(
            sa.and_(c.state == "live", sa.or_(c.valid_to.is_(None), c.valid_to > at),
                    ~sa.func.nora_graph_revoked(c.unit, c.id)),
            c.state == "retired",
        ),
    ))).all()
    live, named = [], []
    for row in rows:
        name = row.content.get("name") if isinstance(row.content, dict) else None
        if row.state == "live" and name is not None:
            tools = row.content.get("tools")
            live.append((row.id, str(name),
                         tuple(str(t) for t in tools) if isinstance(tools, list) else ()))
        elif row.state == "retired" and not row.operator and name is not None:
            named.append((str(name), row.asserted_at))
    return SkillInventory(
        tuple(live), tuple(row.asserted_at for row in rows
                           if row.state == "retired" and row.operator), tuple(named),
    )


def deed_revoked() -> sa.ColumnElement[bool]:
    """A forgotten request, intention or item withdraws the whole deed."""
    d = GRAPH_DEED.c
    return sa.func.nora_deed_revoked(
        d.unit, d.started_by, d.intention_id, sa.func.to_jsonb(d["items"]),
    )


async def skill_deeds(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...], now: datetime,
) -> Mapping[str, DeedRecord]:
    """Each cited deed that is still readable: its pass, whether it got the result and for what,
    and the tool calls it folds. A deed missing here is not one admission can count."""
    if not ids:
        return {}
    d, v = GRAPH_DEED.c, INTENTION_VERDICT.c
    achieved = sa.select(v.intention_id).where(
        v.unit == d.unit, v.ending == "achieved", visible_to_reads(INTENTION_VERDICT),
        sa.or_(v.intention_id == d.intention_id, v.witness_id == sa.any_(d["items"])),
    ).order_by(v.intention_id).limit(1).scalar_subquery()
    deeds = (await conn.execute(sa.select(
        d.graph_id, d.pass_id, d["items"], d.incomplete, d.outcome, d.started_by,
        sa.func.coalesce(d.occurred_at, d.asserted_at).label("at"), achieved.label("achieved"),
    ).where(
        d.unit == unit, d.graph_id.in_(ids), d.state == "live", d.outcome == "answered",
        visible_to_reads(GRAPH_DEED), ~deed_revoked(),
    ))).all()
    items = {item for row in deeds for item in row.items}
    calls: dict[str, DeedCall] = {}
    if items:
        o = NORA_PASS_OUTPUT.c
        for key, content in await conn.execute(sa.select(o.graph_id, o.content).where(
            o.unit == unit, o.graph_id.in_(items), o.output_kind == "tool_call",
            o.state == "live", visible_to_reads(NORA_PASS_OUTPUT),
        )):
            call = parse_tool_call(content)
            if call is None:
                continue
            urls, hosts = call_addresses(call.get("arguments"))
            calls[key] = DeedCall(str(call.get("tool") or ""), is_ok(call.get("status")),
                                  urls, hosts)
    records: dict[str, DeedRecord] = {}
    for row in deeds:
        answered = not row.incomplete and await answer_standing(
            conn, unit, row.pass_id, row.started_by, row.at, now) == "stood"
        achieved_for = row.achieved if not row.incomplete else None
        records[row.graph_id] = DeedRecord(
            row.graph_id, row.pass_id, answered or achieved_for is not None,
            row.started_by if answered else achieved_for, row.started_by,
            tuple(calls[item] for item in row.items if item in calls),
        )
    return records


async def loaded_answers(
    conn: AsyncConnection, unit: str, skill: sa.RowMapping, resting: sa.Subquery,
    now: datetime,
) -> tuple[int, int]:
    """Support and contradiction from answers given after loading the skill: one stood a day
    uncorrected, or was corrected. A pass whose decision rests on the skill is graded by its
    verdict instead, so it is left out here."""
    content = skill_content(skill["content"])
    if content is None:
        return 0, 0
    d, o, i = GRAPH_DEED.c, NORA_PASS_OUTPUT.c, INTENTION.c
    rested = sa.select(resting.c.intention_id)
    rested_passes = sa.select(i["pass"]).where(
        i.unit == unit, i.id.in_(rested), i["pass"].is_not(None), visible_to_reads(INTENTION),
    )
    rows = await conn.execute(sa.select(
        d.graph_id, d.pass_id, d.started_by, sa.func.coalesce(d.occurred_at, d.asserted_at),
        o.content,
    ).select_from(GRAPH_DEED.join(
        NORA_PASS_OUTPUT, sa.and_(o.unit == d.unit, o.graph_id == sa.any_(d["items"])),
    )).where(
        d.unit == unit, d.state == "live", d.outcome == "answered", ~d.incomplete,
        o.output_kind == "tool_call", o.state == "live", visible_to_reads(GRAPH_DEED),
        visible_to_reads(NORA_PASS_OUTPUT), ~deed_revoked(),
        sa.or_(d.intention_id.is_(None), d.intention_id.not_in(rested)),
        d.pass_id.not_in(rested_passes),
    ).order_by(d.graph_id))
    loaded: dict[str, tuple[str, str | None, datetime]] = {}
    for deed, pass_id, request, at, raw in rows:
        call = parse_tool_call(raw)
        arguments = call.get("arguments") if call else None
        if (call and call.get("tool") == SKILLS_TOOL and is_ok(call.get("status"))
                and isinstance(arguments, dict) and arguments.get("skill_name") == content.name):
            loaded[deed] = (pass_id, request, at)
    support = contradiction = 0
    for pass_id, request, at in loaded.values():
        standing = await answer_standing(conn, unit, pass_id, request, at, now)
        support += standing == "stood"
        contradiction += standing == "corrected"
    return support, contradiction
