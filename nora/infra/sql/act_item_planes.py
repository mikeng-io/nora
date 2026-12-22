"""Register executor log items with the authority of the act or pass that produced them."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import room_ref, split_room
from nora.infra.sql.cognitive_graph_schema import NORA_ACT
from nora.memory import active_act_authority

_PROVENANCE = ("writer", "occasion", "pass", "trace", "model", "rev_code",
               "rev_instruction", "rev_skill", "rev_config", "rev_identity", "rev_policy")


def _in_pass_room(pass_room: str | None, platform: str | None, room: str) -> bool:
    """A pass records its full room; an executor row may know only the bare id."""
    if pass_room is None:
        return False
    pass_platform, pass_id = split_room(pass_room)
    return pass_id == room and platform in (None, pass_platform)


async def executor_item_planes(
    conn: AsyncConnection, table: sa.Table, row_id: UUID, at: datetime, *,
    room: str, platform: str | None = None, identity: str | None = None,
    task_id: UUID | None = None, tag: str | None = None,
) -> dict[str, Any]:
    sync_connection = conn.sync_connection
    if sync_connection is None:
        return {}
    registration = sync_connection.get_execution_options().get("item_registration")
    if registration is None:
        return {}
    active = active_act_authority()
    context = active.pass_context if active is not None else None
    parent = None
    if task_id is not None:
        act = NORA_ACT.c
        parent = (await conn.execute(sa.select(
            act.id, act.unit, act.origin_room, act.identities, act.writer, act.occasion,
            act["pass"], act.trace, act.model, act.rev_code, act.rev_instruction, act.rev_skill,
            act.rev_config, act.rev_identity, act.rev_policy,
        ).where(act.executor == "computer.dispatch", act.idempotency_key == str(task_id)),
        )).mappings().one_or_none()
    stamp = {}
    origin: str | None
    if parent is not None:
        unit, origin = parent["unit"], parent["origin_room"]
        identities = parent["identities"]
        stamp = {key: parent[key] for key in _PROVENANCE}
        stamp["act_id"] = parent["id"]
    elif (active is not None and context is not None and tag == context.pass_id
          and _in_pass_room(context.room, platform, room)):
        unit, origin, identities = context.unit, context.room, (active.identity,)
        stamp = context.provenance()
    else:
        # A row without its platform cannot name its room, so it records none.
        unit = registration.scope.room_unit(platform, room) if platform else None
        origin, identities = room_ref(platform, room) if platform else None, (identity,)
    planes = await registration.planes(
        conn, table, unit=unit, occurred_at=at, identities=identities, room=origin,
        key=(row_id,),
    )
    return {**planes, **stamp}
