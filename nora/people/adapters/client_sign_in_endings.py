"""All of a person's client sign-ins ended, or a membership of theirs: told by the managed store,
inside the transaction that ended it, so the clean-up at the issuer is owed."""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.changes import management_notice
from nora.infra.sql.changes import publish
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.people.domain.sessions import CLEAR_CLIENT_SIGN_INS, LEFT


async def client_sign_ins_ended(conn: AsyncConnection, person_id: str) -> None:
    """Owe the clean-up in the operation journal and tell the person."""
    await _owe(conn, {"person": person_id})
    await publish(conn, management_notice("client-sign-ins", person=person_id))


async def membership_ended(conn: AsyncConnection, person_id: str) -> None:
    """Owe the end of what apps were told of them, if this was their last membership."""
    await _owe(conn, {"person": person_id, LEFT: True})


async def _owe(conn: AsyncConnection, ended: dict[str, Any]) -> None:
    await conn.execute(sa.insert(MANAGED_OPERATION).values(
        operation_id=f"clear-client-sign-ins:{uuid.uuid4()}", kind=CLEAR_CLIENT_SIGN_INS,
        state="pending", steps={"apps": "pending", "hydra": "pending"}, snapshot=ended))
