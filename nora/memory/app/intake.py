"""Use case for `intake` `dispute` and `forget`: a person acts on a claim about themselves."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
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
    _SHOWN_PARTS,
    DEFAULT_READ_TIMEOUT_SECONDS,
    RoomKey,
    ViewerAccess,
    ViewerScopeSnapshot,
)
from nora.memory.domain.operations import (
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationKind,
    MemoryOperationRecord,
    MemoryOperations,
    MemoryOperationWrite,
)

log = logging.getLogger("nora.memory.intake")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_OPS_SOURCE = "intake.operations"

Answer = OperationAnswer[MemoryOperationRecord]


class ClaimSight(Protocol):
    """The claims read, narrowed to one claim (`SqlSubjectClaims.read` with `claim_id`)."""

    def __call__(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[RoomKey],
        claim_id: str | None = None, with_hidden: bool = False,
    ) -> Awaitable[tuple[dict[str, Any], ...]]: ...


class _Unsettled(Exception):  # noqa: N818 — becomes the `unavailable` answer
    """Authority could not be reached."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


class ClaimOperations:
    """Apply a person's dispute or forget once per id, under managed authority, and read it back."""

    def __init__(
        self,
        *,
        store: MemoryOperations,
        sight: ClaimSight,
        viewer_access: ViewerAccess,
        clock: Callable[[], datetime] = _now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._store = store
        self._sight = sight
        self._viewer_access = viewer_access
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
            digest=op.digest, outcome="rejected", reason="operation_conflict", current=None,
            recorded_at=observed_at,
        ), observed_at)

    async def _access(self, actor: str) -> ViewerScopeSnapshot:
        result = await self._viewer_access(actor)
        if isinstance(result, CheckResult):
            raise _Unsettled
        return result

    async def _sees(
        self, actor: str, unit: str, claim_id: str, access: ViewerScopeSnapshot, *,
        with_hidden: bool = False,
    ) -> bool:
        """Whether the claims read would show `actor` this claim under `access`."""
        if unit not in access.units:
            return False
        rows = await asyncio.wait_for(
            self._sight(
                unit=unit, viewer=actor, viewer_rooms=access.rooms, claim_id=claim_id,
                with_hidden=with_hidden,
            ),
            timeout=self._read_timeout,
        )
        return any(str(row["id"]) == claim_id and row.get("part") in _SHOWN_PARTS for row in rows)

    async def _refusal(
        self, actor: str, unit: str, subject: str, access: ViewerScopeSnapshot,
    ) -> tuple[Literal["no_such_claim", "stale_claim"], str | None]:
        """Why a claim is refused: one answer, unless the actor sees its successor."""
        if unit in access.units:
            current = await asyncio.wait_for(
                self._store.current_claim(unit=unit, claim_id=subject),
                timeout=self._read_timeout,
            )
            if current is not None and await self._sees(actor, unit, current, access):
                return "stale_claim", current
        return "no_such_claim", None

    async def _recorded(
        self, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        return await asyncio.wait_for(
            self._store.operation(actor=actor, operation_id=operation_id),
            timeout=self._read_timeout,
        )

    async def _reject(
        self, op: MemoryOperationIn, reason: Literal["no_such_claim", "stale_claim"],
        current: str | None, observed_at: datetime,
    ) -> Answer:
        rejected = MemoryOperationIn(
            actor=op.actor, id=op.id, kind=op.kind, unit=op.unit, subject=op.subject,
            digest=op.digest, outcome="rejected", reason=reason, current=current,
        )
        return self._from_write(await self._store.record_rejection(rejected), op, observed_at)

    async def apply(
        self, *, actor: str, operation_id: UUID, kind: MemoryOperationKind, unit: str,
        subject: str,
    ) -> Answer:
        """Dispute or forget one claim about `actor`; a repeat answers its first record."""
        observed_at = self._clock()
        op = MemoryOperationIn(
            actor=actor, id=operation_id, kind=kind, unit=unit, subject=subject,
            digest=operation_digest({"kind": kind, "unit": unit, "subject": subject}),
            outcome="complete",
        )
        try:
            # Before anything else: a claim the first send hid must still answer complete.
            existing = await self._recorded(actor, operation_id)
            if existing is not None:
                return self._from_write(
                    MemoryOperationWrite("repeat", existing)
                    if existing.digest == op.digest else MemoryOperationWrite("conflict"),
                    op, observed_at,
                )
            before = await self._access(actor)
            hidden = kind == "forget"
            if not await self._sees(actor, unit, subject, before, with_hidden=hidden):
                reason, current = await self._refusal(actor, unit, subject, before)
                return await self._reject(op, reason, current, observed_at)
            # Asked again as the effect applies, outside any transaction.
            after = await self._access(actor)
            changed = (after.units, after.rooms) != (before.units, before.rooms)
            if changed and not await self._sees(actor, unit, subject, after, with_hidden=hidden):
                return await self._reject(op, "no_such_claim", None, observed_at)
            written = await self._store.apply(op, at=observed_at)
            if written.status == "gone":
                return await self._reject(op, "no_such_claim", None, observed_at)
            return self._from_write(written, op, observed_at)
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
