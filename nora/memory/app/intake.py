"""Use case for `intake` `dispute` and `forget`: a person acts on a claim about themselves; and
what every kind of memory's own shares, one record per id."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    operation_digest,
)
from nora.domain.managed import CheckResult
from nora.memory.app.subject_claims import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ViewerAccess,
    ViewerScopeSnapshot,
)
from nora.memory.domain.operations import (
    ClaimActing,
    ClaimOperationKind,
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationKind,
    MemoryOperationRecord,
    MemoryOperations,
    MemoryOperationWrite,
    MemoryRejectionReason,
    OperationRecords,
)

log = logging.getLogger("nora.memory.intake")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_OPS_SOURCE = "intake.operations"

Answer = OperationAnswer[MemoryOperationRecord]


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Authority could not be reached."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


class RecordedOperations:
    """One record per actor and id: a repeat answers the first, another effect is refused."""

    def __init__(
        self,
        *,
        store: OperationRecords,
        clock: Callable[[], datetime] = _now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._store = store
        self._clock = clock
        self._read_timeout = read_timeout

    def _answer(self, record: MemoryOperationRecord, observed_at: datetime) -> Answer:
        return OperationAnswer(
            outcome=OperationOutcome(record.outcome), payload=record,
            observed_at=observed_at, source=_OPS_SOURCE, scope=_SELF_SCOPE,
        )

    def _failed(
        self,
        outcome: Literal[OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN],
        observed_at: datetime,
    ) -> Answer:
        return OperationAnswer(
            outcome=outcome, payload=None, observed_at=observed_at, source=_OPS_SOURCE,
            scope=_SELF_SCOPE, failed_sources=(_OPS_SOURCE,), complete=False,
        )

    def _from_write(
        self, write: MemoryOperationWrite, op: MemoryOperationIn, observed_at: datetime,
    ) -> Answer:
        if write.record is not None:
            return self._answer(write.record, observed_at)
        # A conflict changes nothing and is never recorded over the first record.
        return self._answer(MemoryOperationRecord(
            actor=op.actor, id=op.id, kind=op.kind, unit=op.unit, subject=op.subject,
            digest=op.digest, outcome="rejected", reason="operation_conflict",
            recorded_at=observed_at,
        ), observed_at)

    async def _recorded(
        self, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        return await asyncio.wait_for(
            self._store.operation(actor=actor, operation_id=operation_id),
            timeout=self._read_timeout,
        )

    async def _reject(
        self, op: MemoryOperationIn, reason: MemoryRejectionReason, observed_at: datetime,
    ) -> Answer:
        rejected = replace(op, outcome="rejected", reason=reason)
        return self._from_write(await self._store.record_rejection(rejected), op, observed_at)

    async def _once(
        self, *, actor: str, operation_id: UUID, kind: MemoryOperationKind, unit: str,
        subject: str, effect: Callable[[MemoryOperationIn, datetime], Awaitable[Answer]],
        seen: str | None = None,
    ) -> Answer:
        """The record an id already holds, else what `effect` answers. `seen`: a named revision."""
        observed_at = self._clock()
        op = MemoryOperationIn(
            actor=actor, id=operation_id, kind=kind, unit=unit, subject=subject,
            digest=operation_digest({"kind": kind, "unit": unit, "subject": subject,
                                     **({} if seen is None else {"revision": seen})}),
            outcome="complete",
        )
        try:
            # Before anything else: what the first send took away must still answer complete.
            existing = await self._recorded(actor, operation_id)
            if existing is not None:
                return self._from_write(
                    MemoryOperationWrite("repeat", existing)
                    if existing.digest == op.digest else MemoryOperationWrite("conflict"),
                    op, observed_at,
                )
            return await effect(op, observed_at)
        except MemoryCommitUncertainError as exc:
            log.error(
                "intake operation commit uncertain: kind=%s error=%s",
                kind, type(exc.__cause__ or exc).__name__,
            )
            return self._failed(OperationOutcome.UNCERTAIN, observed_at)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log a claim, unit or actor
            log.error("intake operation failed: kind=%s error=%s", kind, type(exc).__name__)
            return self._failed(OperationOutcome.UNAVAILABLE, observed_at)

    async def get_operation(
        self, actor: str, *, operation_id: str,
    ) -> Read[MemoryOperationRecord]:
        """Read back one of the actor's own records; asks no claim access."""
        observed_at = self._clock()
        parsed = _parse_uuid(operation_id)
        try:
            record = None if parsed is None else await self._recorded(actor, parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("intake operation read failed: error=%s", type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_OPS_SOURCE, scope=_SELF_SCOPE, failed_sources=(_OPS_SOURCE,),
                complete=False,
            )
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if record is None else ReadOutcome.OK,
            payload=record, observed_at=observed_at, source=_OPS_SOURCE, scope=_SELF_SCOPE,
        )


class ClaimOperations(RecordedOperations):
    """Apply a person's dispute or forget once per id, under managed authority, and read it back."""

    def __init__(
        self,
        *,
        store: MemoryOperations,
        claims: ClaimActing,
        viewer_access: ViewerAccess,
        clock: Callable[[], datetime] = _now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
        outside: bool = False,
    ) -> None:
        super().__init__(store=store, clock=clock, read_timeout=read_timeout)
        self._claims = claims
        # For an MCP client: a claim it is not told of is no such claim.
        self._outside = {"outside": True} if outside else {}
        self._viewer_access = viewer_access

    async def _access(self, actor: str) -> ViewerScopeSnapshot:
        result = await self._viewer_access(actor)
        if isinstance(result, CheckResult):
            raise _Unsettled
        return result

    async def _can_act(
        self, kind: ClaimOperationKind, actor: str, unit: str, claim_id: str,
        access: ViewerScopeSnapshot,
    ) -> bool:
        """`ClaimActing.can_act` under `access`, inside the read's time bound."""
        if unit not in access.units:
            return False
        return await asyncio.wait_for(
            self._claims.can_act(
                kind=kind, actor=actor, unit=unit, claim_id=claim_id,
                viewer_rooms=access.rooms, **self._outside,
            ),
            timeout=self._read_timeout,
        )

    async def apply(
        self, *, actor: str, operation_id: UUID, kind: ClaimOperationKind, unit: str,
        subject: str,
    ) -> Answer:
        """Dispute or forget one claim about `actor`; a repeat answers its first record."""

        async def _effect(op: MemoryOperationIn, observed_at: datetime) -> Answer:
            before = await self._access(actor)
            if not await self._can_act(kind, actor, unit, subject, before):
                return await self._reject(op, "no_such_claim", observed_at)
            # Asked again as the effect applies, outside any transaction.
            after = await self._access(actor)
            changed = (after.units, after.rooms) != (before.units, before.rooms)
            if changed and not await self._can_act(kind, actor, unit, subject, after):
                return await self._reject(op, "no_such_claim", observed_at)
            written = await self._store.apply(op, at=observed_at)
            if written.status == "gone":
                return await self._reject(op, "no_such_claim", observed_at)
            return self._from_write(written, op, observed_at)

        return await self._once(
            actor=actor, operation_id=operation_id, kind=kind, unit=unit, subject=subject,
            effect=_effect,
        )
