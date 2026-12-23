"""All of a person's client sign-ins ended: told by the managed store, inside the transaction
that ended them, so the clean-up at the issuer is owed and their open pages hear of it."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.changes import management_notice
from nora.infra.sql.changes import publish
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.people.domain.sessions import CLEAR_CLIENT_SIGN_INS


async def client_sign_ins_ended(conn: AsyncConnection, person_id: str) -> None:
    """Owe the clean-up in the operation journal and tell the person."""
    await conn.execute(sa.insert(MANAGED_OPERATION).values(
        operation_id=f"clear-client-sign-ins:{uuid.uuid4()}", kind=CLEAR_CLIENT_SIGN_INS,
        state="pending", steps={"hydra": "pending"}, snapshot={"person": person_id}))
    await publish(conn, management_notice("client-sign-ins", person=person_id))
