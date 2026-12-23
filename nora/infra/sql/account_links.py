"""Durable pending link consent; ownership publication belongs to the service.

The request row serializes decisions from both holders. Operation keys are
serialized separately so a retry cannot become a different request or effect.
This store never transfers accounts or treats an approval as published access.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any, cast

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.account_linking import (
    ConsentProof,
    LinkState,
    LinkStateError,
    PendingLink,
    challenge_now,
)
from nora.domain.changes import own_accounts_change
from nora.domain.identity import Identifier
from nora.domain.management import LinkApproval, LinkRefusal, LinkSide, Operation
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import (
    MANAGED_LINK_DECISION,
    MANAGED_LINK_DELIVERY,
    MANAGED_LINK_REQUEST,
)

_LINK = TypeAdapter(PendingLink)


def _json(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Mapping):
        return {key.value if isinstance(key, Enum) else key: item for key, item in value.items()}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, frozenset):
        return sorted(value)
    raise TypeError("unsupported link evidence value")


def _snapshot(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(json.dumps(value, default=_json, sort_keys=True)))


def _decode(value: object) -> PendingLink:
    return _LINK.validate_json(json.dumps(value), strict=True, extra="forbid")


async def _operation_lock(connection: AsyncConnection, operation_id: str) -> None:
    await connection.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended("managed-link-operation:" + operation_id, 0),
    )))


def _evidence(operation: Operation, proof: ConsentProof, now: datetime) -> dict[str, Any]:
    # Persist authenticated provenance, never the transferable private nonce.
    return _snapshot({
        "operation": operation,
        "proof": {"account": proof.account, "issuer": proof.issuer,
                  "surface": proof.surface, "authenticated_at": proof.authenticated_at,
                  "request_id": proof.request_id,
                  "nonce_hash": hashlib.sha256(proof.nonce.encode()).hexdigest()},
        "recorded_at": now,
    })


def _effect_id(evidence: dict[str, Any]) -> str:
    # A fresh authentication for the same retry does not change its effect;
    # the first accepted proof remains the durable evidence for that decision.
    effect = {"operation": evidence["operation"],
              "proof": {key: value for key, value in evidence["proof"].items()
                        if key != "authenticated_at"}}
    return hashlib.sha256(json.dumps(effect, sort_keys=True).encode()).hexdigest()


async def _tell_both(connection: AsyncConnection, link: PendingLink) -> None:
    """Tell the holders of both accounts that their open requests changed."""
    for person_id in sorted(set(link.owners.values())):
        await publish(connection, own_accounts_change(person_id, "links"))


def _moment(name: str) -> sa.ColumnElement[datetime]:
    return sa.cast(MANAGED_LINK_REQUEST.c.snapshot[name].astext, sa.DateTime(timezone=True))


class SqlLinkRequests:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def create(
        self, link: PendingLink, *, nonces: Mapping[LinkSide, str]
    ) -> PendingLink:
        if link.state is not LinkState.PENDING or link.approved:
            raise LinkStateError("create requires a new undecided request")
        if (set(nonces) != set(LinkSide) or any(
                hashlib.sha256(nonces[side].encode()).hexdigest()
                != link.nonce_hashes[side] for side in LinkSide)):
            raise LinkStateError("challenges disagree with the request's recorded digests")
        async with self._engine.begin() as connection:
            await _operation_lock(connection, link.request_id)
            decision = await connection.scalar(sa.select(MANAGED_LINK_DECISION.c.operation_id)
                .where(MANAGED_LINK_DECISION.c.operation_id == link.request_id))
            if decision is not None:
                raise LinkStateError("operation identity already names a decision")
            existing = await connection.scalar(sa.select(MANAGED_LINK_REQUEST.c.snapshot)
                .where(MANAGED_LINK_REQUEST.c.request_id == link.request_id).with_for_update())
            if existing is not None:
                recorded = _decode(existing)
                if recorded.effect_id != link.effect_id:
                    raise LinkStateError("request identity already names a different effect")
                return recorded
            await connection.execute(sa.insert(MANAGED_LINK_REQUEST).values(
                request_id=link.request_id, snapshot=_snapshot(link),
            ))
            await connection.execute(sa.insert(MANAGED_LINK_DELIVERY).values([
                {"request_id": link.request_id, "side": side.value,
                 "nonce": nonces[side]}
                for side in LinkSide
            ]))
            await _tell_both(connection, link)
            return link

    async def get(self, request_id: str) -> PendingLink | None:
        async with self._engine.connect() as connection:
            value = await connection.scalar(sa.select(MANAGED_LINK_REQUEST.c.snapshot)
                .where(MANAGED_LINK_REQUEST.c.request_id == request_id))
            return None if value is None else _decode(value)

    async def challenge(self, request_id: str, *, side: LinkSide) -> str | None:
        async with self._engine.connect() as connection:
            row = (await connection.execute(
                sa.select(MANAGED_LINK_DELIVERY.c.nonce, MANAGED_LINK_REQUEST.c.snapshot)
                .join_from(MANAGED_LINK_DELIVERY, MANAGED_LINK_REQUEST)
                .where(MANAGED_LINK_DELIVERY.c.request_id == request_id)
                .where(MANAGED_LINK_DELIVERY.c.side == side.value))).one_or_none()
            return None if row is None else challenge_now(
                row.nonce, _decode(row.snapshot).choices)

    async def decide(
        self, operation: Operation, proof: ConsentProof, *, now: datetime,
    ) -> PendingLink:
        payload = operation.payload
        if not isinstance(payload, LinkApproval | LinkRefusal):
            raise LinkStateError("expected a private holder decision")
        evidence = _evidence(operation, proof, now)
        effect_id = _effect_id(evidence)
        async with self._engine.begin() as connection:
            await _operation_lock(connection, operation.operation_id)
            named_request = await connection.scalar(sa.select(MANAGED_LINK_REQUEST.c.request_id)
                .where(MANAGED_LINK_REQUEST.c.request_id == operation.operation_id))
            if named_request is not None:
                raise LinkStateError("operation identity already names a request")
            previous = (await connection.execute(sa.select(MANAGED_LINK_DECISION).where(
                MANAGED_LINK_DECISION.c.operation_id == operation.operation_id,
            ))).first()
            if previous is not None and (
                previous.request_id != payload.request_id or previous.effect_id != effect_id
            ):
                raise LinkStateError("decision identity already names a different effect")
            value = await connection.scalar(sa.select(MANAGED_LINK_REQUEST.c.snapshot)
                .where(MANAGED_LINK_REQUEST.c.request_id == payload.request_id).with_for_update())
            if value is None:
                raise LinkStateError("unknown private link request")
            link = _decode(value)
            if previous is not None:
                return link
            changed = link.decide(operation, proof, now=now)
            await connection.execute(sa.insert(MANAGED_LINK_DECISION).values(
                operation_id=operation.operation_id, request_id=payload.request_id,
                effect_id=effect_id, evidence=evidence,
            ))
            await connection.execute(sa.update(MANAGED_LINK_REQUEST)
                .where(MANAGED_LINK_REQUEST.c.request_id == payload.request_id)
                .values(snapshot=_snapshot(changed)))
            await _tell_both(connection, changed)
            return changed

    async def choose_survivor(
        self, request_id: str, *, effect_id: str, person_id: str, now: datetime,
    ) -> PendingLink:
        r, d = MANAGED_LINK_REQUEST.c, MANAGED_LINK_DELIVERY.c
        async with self._engine.begin() as connection:
            value = await connection.scalar(
                sa.select(r.snapshot).where(r.request_id == request_id).with_for_update())
            link = None if value is None else _decode(value)
            if link is None or link.effect_id != effect_id:
                raise LinkStateError("the request moved on")
            sent = {LinkSide(row.side): row.nonce for row in await connection.execute(
                sa.select(d.side, d.nonce).where(d.request_id == request_id))}
            changed = link.choose_survivor(person_id, sent=sent, now=now)
            await connection.execute(sa.update(MANAGED_LINK_REQUEST)
                .where(r.request_id == request_id).values(snapshot=_snapshot(changed)))
            await _tell_both(connection, changed)
            return changed

    async def _requests(self, *where: sa.ColumnElement[bool]) -> tuple[PendingLink, ...]:
        # ponytail: reads the snapshots unindexed; one row per link ever asked for stays small.
        r = MANAGED_LINK_REQUEST.c
        async with self._engine.connect() as connection:
            rows = await connection.scalars(sa.select(r.snapshot).where(*where).order_by(
                _moment("created_at"), r.request_id))
            return tuple(_decode(row) for row in rows)

    async def open_for(self, person_id: str, *, now: datetime) -> tuple[PendingLink, ...]:
        snapshot = MANAGED_LINK_REQUEST.c.snapshot
        state = snapshot["state"].astext
        return await self._requests(
            sa.or_(*(snapshot["owners"][side.value].astext == person_id for side in LinkSide)),
            sa.or_(state == LinkState.COMMITTING.value,
                   sa.and_(state == LinkState.PENDING.value, _moment("expires_at") > now)))

    async def opened_since(self, moment: datetime) -> tuple[PendingLink, ...]:
        return await self._requests(_moment("created_at") >= moment)

    async def that_brought(self, account_ids: Collection[str]) -> tuple[PendingLink, ...]:
        snapshot = MANAGED_LINK_REQUEST.c.snapshot
        return await self._requests(
            snapshot["state"].astext == LinkState.COMMITTED.value,
            snapshot["brought"].has_any(sa.cast(sorted(account_ids), ARRAY(sa.Text))))

    async def begin_commit(
        self, request_id: str, *, owners: Mapping[Identifier, str],
        active_people: frozenset[str], revisions: Mapping[str, str],
        now: datetime, kept: frozenset[str] = frozenset(), brought: frozenset[str] = frozenset(),
    ) -> PendingLink:
        """The approval-to-COMMITTING transition under the request's lock —
        live owners/lifecycle/revisions are supplied by the caller, who holds
        the store mutation lock so the reads cannot drift before publish."""
        async with self._engine.begin() as connection:
            await _operation_lock(connection, request_id)
            value = await connection.scalar(sa.select(MANAGED_LINK_REQUEST.c.snapshot)
                .where(MANAGED_LINK_REQUEST.c.request_id == request_id).with_for_update())
            if value is None:
                raise LinkStateError("unknown private link request")
            link = _decode(value)
            changed = link.begin_commit(
                now=now, owners=owners, active_people=active_people,
                revisions=revisions, kept=kept, brought=brought)
            await connection.execute(sa.update(MANAGED_LINK_REQUEST)
                .where(MANAGED_LINK_REQUEST.c.request_id == request_id)
                .values(snapshot=_snapshot(changed)))
            await _tell_both(connection, changed)
            return changed

    async def close(self, request_id: str) -> None:
        r = MANAGED_LINK_REQUEST.c
        async with self._engine.begin() as connection:
            value = await connection.scalar(
                sa.select(r.snapshot).where(r.request_id == request_id).with_for_update())
            link = None if value is None else _decode(value)
            if link is None or link.close() is link:
                return
            await connection.execute(sa.update(MANAGED_LINK_REQUEST)
                .where(r.request_id == request_id).values(snapshot=_snapshot(link.close())))
            await _tell_both(connection, link)

    async def mark_committed(self, request_id: str) -> PendingLink:
        async with self._engine.begin() as connection:
            await _operation_lock(connection, request_id)
            value = await connection.scalar(sa.select(MANAGED_LINK_REQUEST.c.snapshot)
                .where(MANAGED_LINK_REQUEST.c.request_id == request_id).with_for_update())
            if value is None:
                raise LinkStateError("unknown private link request")
            changed = _decode(value).mark_committed()
            await connection.execute(sa.update(MANAGED_LINK_REQUEST)
                .where(MANAGED_LINK_REQUEST.c.request_id == request_id)
                .values(snapshot=_snapshot(changed)))
            return changed

    async def aclose(self) -> None:
        await self._engine.dispose()
