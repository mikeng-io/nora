"""Operation use cases for the `documents` API contract: archive, delete, restore and read-back."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from nora.documents.app.changes import (
    CommitUncertainError,
    RestoreResult,
    StateChangeResult,
    change_document_state,
    restore_revision,
)
from nora.documents.app.reads import NamedRooms
from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.documents import (
    DocumentOperationIn,
    DocumentOperationKind,
    DocumentOperationRecord,
    DocumentRejectionReason,
    DocumentStore,
)

log = logging.getLogger("nora.documents.operations")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_OPS_SOURCE = "documents.operations"
_UNSUPPORTED_KINDS: frozenset[str] = frozenset({"publish", "revise"})


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def operation_digest(
    *,
    kind: DocumentOperationKind,
    subject: UUID,
    observed_revision: int,
    revision: int | None = None,
) -> str:
    """Canonical SHA-256 of an operation's effect for per-actor idempotency checks."""
    canonical: dict[str, Any] = {
        "kind": kind,
        "subject": str(subject),
        "observed_revision": observed_revision,
    }
    if revision is not None:
        canonical["revision"] = revision
    raw = json.dumps(canonical, separators=(",", ":"), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def _conflict_record(
    *,
    actor: str,
    operation_id: UUID,
    kind: DocumentOperationKind,
    subject: UUID,
    digest: str,
    recorded_at: datetime,
) -> DocumentOperationRecord:
    return DocumentOperationRecord(
        actor=actor,
        id=operation_id,
        kind=kind,
        subject=subject,
        digest=digest,
        outcome="rejected",
        reason="operation_conflict",
        revision=None,
        state=None,
        recorded_at=recorded_at,
    )


def _map_state_rejection(
    result: StateChangeResult,
) -> tuple[DocumentRejectionReason, int | None]:
    if result.status == "stale_revision":
        return "stale_revision", result.current_revision
    return "no_such_document", None


def _map_restore_rejection(
    result: RestoreResult,
) -> tuple[DocumentRejectionReason, int | None]:
    if result.status == "conflict":
        return "stale_revision", result.current_revision
    if result.status == "not_active":
        return "not_active", None
    if result.status == "current":
        return "already_current", None
    if result.status == "no_such_revision":
        return "no_such_revision", None
    if result.status == "invalid":
        return "invalid_document", None
    return "no_such_document", None


class DocumentOperations:
    """Apply idempotent document changes under managed authority and read records back."""

    def __init__(
        self,
        *,
        store: DocumentStore,
        named_rooms: NamedRooms,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._store = store
        self._named_rooms = named_rooms
        self._clock = clock

    def _unavailable(self, observed_at: datetime) -> OperationAnswer[DocumentOperationRecord]:
        return OperationAnswer(
            outcome=OperationOutcome.UNAVAILABLE,
            payload=None,
            observed_at=observed_at,
            source=_OPS_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=(_OPS_SOURCE,),
            complete=False,
        )

    def _uncertain(self, observed_at: datetime) -> OperationAnswer[DocumentOperationRecord]:
        return OperationAnswer(
            outcome=OperationOutcome.UNCERTAIN,
            payload=None,
            observed_at=observed_at,
            source=_OPS_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=(_OPS_SOURCE,),
            complete=False,
        )

    def _from_record(
        self, record: DocumentOperationRecord, observed_at: datetime,
    ) -> OperationAnswer[DocumentOperationRecord]:
        return OperationAnswer(
            outcome=OperationOutcome(record.outcome),
            payload=record,
            observed_at=observed_at,
            source=_OPS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def _record_rejection(
        self,
        *,
        actor: str,
        operation_id: UUID,
        kind: DocumentOperationKind,
        subject: UUID,
        digest: str,
        reason: DocumentRejectionReason,
        revision: int | None,
        observed_at: datetime,
    ) -> OperationAnswer[DocumentOperationRecord]:
        written = await self._store.record_operation(
            DocumentOperationIn(
                actor=actor,
                id=operation_id,
                kind=kind,
                subject=subject,
                digest=digest,
                outcome="rejected",
                reason=reason,
                revision=revision,
                state=None,
            )
        )
        if written.status == "conflict":
            return OperationAnswer(
                outcome=OperationOutcome.REJECTED,
                payload=_conflict_record(
                    actor=actor,
                    operation_id=operation_id,
                    kind=kind,
                    subject=subject,
                    digest=digest,
                    recorded_at=observed_at,
                ),
                observed_at=observed_at,
                source=_OPS_SOURCE,
                scope=_SELF_SCOPE,
            )
        if written.record is None:
            return self._unavailable(observed_at)
        return self._from_record(written.record, observed_at)

    def _conflict(
        self,
        *,
        actor: str,
        operation_id: UUID,
        kind: DocumentOperationKind,
        subject: UUID,
        digest: str,
        observed_at: datetime,
    ) -> OperationAnswer[DocumentOperationRecord]:
        return OperationAnswer(
            outcome=OperationOutcome.REJECTED,
            payload=_conflict_record(
                actor=actor,
                operation_id=operation_id,
                kind=kind,
                subject=subject,
                digest=digest,
                recorded_at=observed_at,
            ),
            observed_at=observed_at,
            source=_OPS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def _dispatch(
        self,
        *,
        actor: str,
        kind: DocumentOperationKind,
        subject: UUID,
        observed_revision: int,
        revision: int | None,
        op_in: DocumentOperationIn,
    ) -> StateChangeResult | RestoreResult:
        if kind == "restore" and revision is not None:
            return await restore_revision(
                store=self._store,
                named_rooms=self._named_rooms,
                person_id=actor,
                document_id=subject,
                revision=revision,
                base_revision=observed_revision,
                operation=op_in,
            )
        target_state = (
            "archived" if kind == "archive" else "deleted" if kind == "delete" else "active"
        )
        return await change_document_state(
            store=self._store,
            named_rooms=self._named_rooms,
            person_id=actor,
            document_id=subject,
            state=target_state,
            observed_revision=observed_revision,
            operation=op_in,
        )

    async def apply(
        self,
        *,
        actor: str,
        operation_id: UUID,
        kind: DocumentOperationKind,
        subject: UUID,
        observed_revision: int,
        revision: int | None = None,
    ) -> OperationAnswer[DocumentOperationRecord]:
        """Apply one document operation with per-actor idempotency and transactional recording."""
        observed_at = self._clock()
        if kind in _UNSUPPORTED_KINDS:
            return OperationAnswer(
                outcome=OperationOutcome.UNSUPPORTED,
                payload=None,
                observed_at=observed_at,
                source=_OPS_SOURCE,
                scope=_SELF_SCOPE,
            )
        digest = operation_digest(
            kind=kind,
            subject=subject,
            observed_revision=observed_revision,
            revision=revision,
        )
        try:
            existing = await self._store.operation(actor=actor, operation_id=operation_id)
            if existing is not None:
                if existing.digest == digest:
                    return self._from_record(existing, observed_at)
                return self._conflict(
                    actor=actor, operation_id=operation_id, kind=kind,
                    subject=subject, digest=digest, observed_at=observed_at,
                )
            op_in = DocumentOperationIn(
                actor=actor, id=operation_id, kind=kind,
                subject=subject, digest=digest, outcome="complete",
            )
            res = await self._dispatch(
                actor=actor, kind=kind, subject=subject,
                observed_revision=observed_revision, revision=revision, op_in=op_in,
            )
            if res.status == "unavailable":
                return self._unavailable(observed_at)
            if res.status in ("ok", "duplicate") and res.operation is not None:
                return self._from_record(res.operation, observed_at)
            if res.status == "operation_conflict":
                return self._conflict(
                    actor=actor, operation_id=operation_id, kind=kind,
                    subject=subject, digest=digest, observed_at=observed_at,
                )
            reason, current_rev = (
                _map_restore_rejection(res)
                if isinstance(res, RestoreResult)
                else _map_state_rejection(res)
            )
            return await self._record_rejection(
                actor=actor, operation_id=operation_id, kind=kind, subject=subject,
                digest=digest, reason=reason, revision=current_rev, observed_at=observed_at,
            )
        except CommitUncertainError as exc:
            log.error(
                "document operation commit uncertain: kind=%s error=%s",
                kind,
                type(exc.__cause__ or exc).__name__,
            )
            return self._uncertain(observed_at)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging inputs
            log.error("document operation failed: kind=%s error=%s", kind, type(exc).__name__)
            return self._unavailable(observed_at)

    async def get_operation(
        self, actor: str, *, operation_id: str,
    ) -> Read[DocumentOperationRecord]:
        """Read back one actor's own recorded operation; requires no document access check."""
        observed_at = self._clock()
        parsed = _parse_uuid(operation_id)
        if parsed is None:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=observed_at,
                source=_OPS_SOURCE,
                scope=_SELF_SCOPE,
            )
        try:
            record = await self._store.operation(actor=actor, operation_id=parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("document operation read failed: error=%s", type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE,
                payload=None,
                observed_at=observed_at,
                source=_OPS_SOURCE,
                scope=_SELF_SCOPE,
                failed_sources=(_OPS_SOURCE,),
                complete=False,
            )
        if record is None:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=observed_at,
                source=_OPS_SOURCE,
                scope=_SELF_SCOPE,
            )
        return Read(
            outcome=ReadOutcome.OK,
            payload=record,
            observed_at=observed_at,
            source=_OPS_SOURCE,
            scope=_SELF_SCOPE,
        )
