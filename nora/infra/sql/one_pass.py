"""What the records tell of one pass, thing by thing: its calls, the names of its tools, whether
each thing it sent arrived, what it did besides, and how much it wrote down. No word, person or
room is in it, and none of an argument or a result."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import split_room
from nora.infra.sql.cognitive_graph_schema import (
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema_usage import MODEL_CALL

_C, _OUT, _ACT = MODEL_CALL.c, NORA_PASS_OUTPUT.c, NORA_ACT.c

Verdict = Literal["done", "failed", "uncertain"]
Deed = Literal["document", "social", "vote", "music", "voice", "computer", "helper", "outside_tool"]
#: What an act that sends nothing is, by what carried it out. One that is not here is a step of
#: something else, such as a sign that she types; a test names each.
DID: Mapping[str, Deed] = MappingProxyType({
    "document.write": "document", "social.action": "social", "platform.vote": "vote",
    "music.queue": "music", "music.group": "music", "bridge.music": "music",
    "voice.control": "voice",
    "computer.dispatch": "computer", "computer.run": "computer",
    "computer.workspace": "computer", "browser.connect": "computer",
    "browser.mutation": "computer", "subagent.launch": "helper", "mcp.invoke": "outside_tool"})


@dataclass(frozen=True, slots=True)
class CallMade:
    at: datetime
    job: str
    model: str
    served: str | None
    duration_ms: int
    outcome: str
    input_tokens: int | None
    cached_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True, slots=True)
class ActDone:
    """`platform` only where it went to the room the pass was in: that it went elsewhere could
    tell of somebody's private room. `did` is None for what was sent."""

    at: datetime
    verdict: Verdict
    platform: str | None = None
    did: Deed | None = None


ToolError = Literal["timeout", "refused", "not_found", "error"]


@dataclass(frozen=True, slots=True)
class ToolUse:
    at: datetime
    tool: str
    state: Verdict
    seconds: float | None
    size: int | None
    error: ToolError | None


@dataclass(frozen=True, slots=True)
class PassSteps:
    calls: tuple[CallMade, ...]
    uses: tuple[ToolUse, ...]
    acts: tuple[ActDone, ...]


def verdict_of() -> sa.ColumnElement[str]:
    """How an act ended, by the last that is known of it."""
    outcome = NORA_ACT_OUTCOME.c
    latest = sa.select(outcome.verdict).where(outcome.act_id == _ACT.id).order_by(
        outcome.id.desc()).limit(1).correlate(NORA_ACT).scalar_subquery()
    return sa.func.coalesce(latest, "uncertain")


def tool_of() -> sa.ColumnElement[str | None]:
    """A call's record is one JSON text whose first field is the tool's name; the arguments and the
    result after it stay in the database."""
    return sa.func.substring(_OUT.content[0].astext, r'^\{"tool": "([^"]+)"')


async def pass_steps(conn: AsyncConnection, unit: str, id_: str) -> PassSteps:
    """Each in the order of time, of a pass that is known to be this unit's."""
    calls = (await conn.execute(sa.select(
        _C.at, _C.job, _C.model, _C.served_model, _C.duration_ms, _C.outcome, _C.input_tokens,
        _C.cached_tokens, _C.output_tokens,
    ).where(_C.pass_id == id_, _C.unit_key == unit).order_by(_C.at, _C.id))).all()
    # Old or interrupted receipts may not parse. Only the fixed fields can cross this read.
    raw = _OUT.content[0].astext
    receipt = sa.case((sa.func.pg_input_is_valid(raw, "jsonb"), sa.cast(raw, pg.JSONB)))
    uses = (await conn.execute(sa.select(
        _OUT.asserted_at, tool_of().label("tool"), receipt["status"].astext.label("status"),
        sa.func.jsonb_extract_path(receipt, "seconds").label("seconds"),
        sa.func.jsonb_extract_path(receipt, "bytes").label("size"),
    ).where(
        _OUT.unit == unit, _OUT["pass"] == id_, _OUT.output_kind == "tool_call",
        _OUT.state == "live", graph_visible(NORA_PASS_OUTPUT),
    ).order_by(_OUT.asserted_at, _OUT.id))).all()
    acts = (await conn.execute(sa.select(
        _ACT.asserted_at, _ACT.act_kind, _ACT.executor, verdict_of().label("verdict"),
        sa.case((_ACT.destination == _ACT.origin_room, _ACT.destination)).label("here"),
    ).where(_ACT.unit == unit, _ACT["pass"] == id_, _ACT.state == "live",
            graph_visible(NORA_ACT)).order_by(_ACT.asserted_at, _ACT.id))).all()
    return PassSteps(
        tuple(CallMade(*row) for row in calls),
        tuple(_use(row) for row in uses if row.tool is not None),
        tuple(_done(row) for row in acts if row.act_kind == "delivery" or row.executor in DID))


def _use(row: Any) -> ToolUse:
    error: ToolError | None = None
    state: Verdict = "failed"
    if row.status in ("ok", "success", "done"):
        state = "done"
    elif row.status in ("nothing_found", "not_found"):
        state, error = "done", "not_found"
    elif row.status in ("refused", "denied", "veto"):
        error = "refused"
    elif row.status == "timeout":
        error = "timeout"
    elif row.status in ("failed", "unavailable", "error"):
        error = "error"
    else:
        state = "uncertain"
    return ToolUse(row.asserted_at, row.tool, state,
                   row.seconds if type(row.seconds) in (int, float) else None,
                   row.size if type(row.size) is int else None, error)


def kept(table: sa.Table, unit: Any, id_: Any) -> sa.ScalarSelect[int]:
    """How many it wrote. One that was forgotten since is not counted."""
    return sa.select(sa.func.count()).select_from(table).where(
        table.c.unit == unit, table.c["pass"] == id_, table.c.state != "tombstoned",
        graph_visible(table)).scalar_subquery()


def _done(row: Any) -> ActDone:
    if row.act_kind != "delivery":
        return ActDone(row.asserted_at, row.verdict, did=DID[row.executor])
    return ActDone(row.asserted_at, row.verdict,
                   platform=None if row.here is None else split_room(row.here)[0])
