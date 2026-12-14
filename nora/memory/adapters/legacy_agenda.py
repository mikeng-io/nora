"""Read legacy commitment heads and import them into the graph atomically."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import BODY, Lineage
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, INTENTION, REGISTRY


async def seed_scheduled_intention(
    conn: AsyncConnection, *, unit: str, room: str, requester: str, text: str,
    created_at: datetime, due_at: datetime,
) -> str:
    graph_id = f"intention:{uuid4().hex}"
    await insert_agenda_intention(conn, graph_id, {
        "unit": unit, "origin_room": room,
        "lineage": Lineage.of({BODY: ()}).to_json(),
        "identities": [] if requester == "nora" else [requester],
        "owner": "nora", "owed_to": requester, "asserted_at": created_at,
        "done_when_form": "act_event", "done_when": {"own_delivery": True},
        "delivery_mode": "choose_moment",
        "trigger": _time_trigger(due_at),
    }, text=text, writer="case-seed")
    return graph_id


def _time_trigger(at: datetime) -> dict[str, Any]:
    return {"kind": "time", "at": at.isoformat(), "zone": "UTC"}


async def insert_agenda_intention(
    conn: AsyncConnection, graph_id: str, values: Mapping[str, Any], *, text: str, writer: str,
    reopen_condition: str | None = None,
) -> bool:
    """Keep the source wording as the intention's scoped basis."""
    shared = {
        key: values[key] for key in
        ("unit", "origin_room", "identities", "excluded_identities", "lineage", "asserted_at")
        if key in values
    }
    shared.update(writer=writer, exposure="internal")
    if not await _insert(conn, INTENTION, graph_id, {
        **values, **shared, "basis": "committed", "state": "open", "form": "achieve",
    }):
        return False
    bases = [("", text)]
    if reopen_condition is not None:
        bases.append((":reopen", reopen_condition))
    for suffix, basis in bases:
        claim = graph_id.replace("intention:", "claim:", 1) + suffix
        await _insert(conn, CLAIM, claim, {
            **shared, "basis": "inferred", "reasoning": "told", "confidence": "high",
            "state": "live", "part": "fact",
            "content": {"text": basis},
        })
        await _insert(conn, EDGE, graph_id.replace("intention:", "edge:", 1) + suffix, {
            **shared, "basis": "committed", "state": "live", "type": "rests_on",
            "src_id": graph_id, "dst_id": claim,
        })
    return True


async def _insert(
    conn: AsyncConnection, table: sa.Table, graph_id: str, values: Mapping[str, Any],
) -> bool:
    kind = str(table.name)
    register = insert(REGISTRY).values(
        id=graph_id, unit=values["unit"], kind=kind, table_name=table.name,
    ).on_conflict_do_nothing(index_elements=[REGISTRY.c.id, REGISTRY.c.unit])
    if await conn.scalar(register.returning(REGISTRY.c.id)) is None:
        return False
    await conn.execute(sa.insert(table).values(id=graph_id, kind=kind, **values))
    return True
