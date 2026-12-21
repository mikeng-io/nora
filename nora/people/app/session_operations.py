"""The `management` operation «end a session»: a person ends one of their own sessions.

People own the kind, so its record is people's operation journal, keyed per actor by the
caller-minted id. The session id and any token stay out of every log line.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from nora.domain.api import (
    Caller,
    CallerKind,
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.managed import (
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import list_own_sessions
from nora.people.domain.sessions import SessionAuthority

log = logging.getLogger("nora.people.session_operations")

END_SESSION = "end_session"
_SOURCE = "people.operations"
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_STEP = "kratos"

ManagementRejection = Literal["no_such_session", "operation_conflict"]
_REASONS: dict[str, ManagementRejection] = {
    "no_such_session": "no_such_session", "operation_conflict": "operation_conflict",
}


@dataclass(frozen=True)
class ManagementOperation:
    """One recorded `management` operation as its actor reads it back."""

    id: UUID
    kind: str
    subject: str
    outcome: OperationOutcome
    reason: ManagementRejection | None = None


def _now_utc() -> datetime:
    return datetime.now(UTC)


def journal_id(actor: str, operation_id: UUID) -> str:
    """The journal key of one actor's operation: two people may mint the same id."""
    raw = json.dumps([actor, str(operation_id)], separators=(",", ":"))
    return "management-operation:" + hashlib.sha256(raw.encode()).hexdigest()


def _snapshot(actor: str, operation_id: UUID, session_id: str) -> dict[str, str]:
    return {"actor": actor, "id": str(operation_id), "subject": session_id}


def _from_record(record: OperationRecord) -> ManagementOperation:
    pending = record.state is not OperationJournalState.COMPLETE
    return ManagementOperation(
        id=UUID(record.snapshot["id"]),
        kind=record.kind,
        subject=record.snapshot["subject"],
        outcome=OperationOutcome.UNCERTAIN if pending else OperationOutcome(record.outcome),
        reason=_REASONS.get(record.detail),
    )


def _final(record: OperationRecord, outcome: OperationOutcome, detail: str) -> OperationRecord:
    step = "done" if outcome is OperationOutcome.COMPLETE else "skipped"
    return OperationRecord(
        record.operation_id, record.kind, OperationJournalState.COMPLETE,
        MappingProxyType({_STEP: step}), outcome=outcome.value, detail=detail,
        snapshot=record.snapshot,
    )


class SessionOperations:
    """End a caller's own session, read back that it ended, and read the record back."""

    def __init__(
        self,
        *,
        bindings: BindingStore,
        sessions: SessionAuthority,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._sessions = sessions
        self._clock = clock

    def _answer(
        self, outcome: OperationOutcome, payload: ManagementOperation | None,
        observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        failed = outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=outcome,
            payload=None if failed else payload,
            observed_at=observed_at,
            source=_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=(_SOURCE,) if failed else (),
            complete=not failed,
        )

    def _conflict(
        self, operation_id: UUID, session_id: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        refused = ManagementOperation(
            operation_id, END_SESSION, session_id, OperationOutcome.REJECTED, "operation_conflict",
        )
        return self._answer(OperationOutcome.REJECTED, refused, observed_at)

    async def _reads_ended(self, actor: str, session_id: str) -> bool:
        """Whether `actor`'s session list reads back without `session_id` live."""
        try:
            read, held = await self._sessions.list_sessions(external_id=actor)
        except Exception as exc:  # noqa: BLE001 — fail closed: not seen to have ended
            log.error("end session not read back: error=%s", type(exc).__name__)
            return False
        return (read.status is OutcomeStatus.COMPLETE and held is not None
                and all(item.external_id == actor for item in held)
                and not any(item.session_id == session_id and item.active for item in held))

    async def _recorded_done(self, record: OperationRecord) -> OperationRecord:
        """`record` written complete, or unchanged when the journal cannot say so."""
        final = _final(record, OperationOutcome.COMPLETE, "")
        try:
            written = await self._bindings.update_operation(final)
        except Exception as exc:  # noqa: BLE001 — the effect stands; the record cannot say so
            log.error("end session record not finished: error=%s", type(exc).__name__)
            return record
        return final if written.status is OutcomeStatus.COMPLETE else record

    async def _settled(self, record: OperationRecord) -> OperationRecord:
        """Record a pending end complete once it reads back; never send it again."""
        if record.state is OperationJournalState.COMPLETE or not await self._reads_ended(
            record.snapshot["actor"], record.snapshot["subject"],
        ):
            return record
        return await self._recorded_done(record)

    def _answer_from(
        self, record: OperationRecord, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        found = _from_record(record)
        return self._answer(found.outcome, found, observed_at)

    async def _replay(
        self, recorded: OperationRecord, pending: OperationRecord, operation_id: UUID,
        session_id: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        """Answer from what the journal holds for this id: its record, or a conflict."""
        if recorded.kind != END_SESSION or dict(recorded.snapshot) != dict(pending.snapshot):
            return self._conflict(operation_id, session_id, observed_at)
        return self._answer_from(await self._settled(recorded), observed_at)

    async def end(
        self, caller: Caller, *, operation_id: UUID, session_id: str,
    ) -> OperationAnswer[ManagementOperation]:
        """End `session_id` if it is the caller's own; anyone else's and an unknown id are
        refused alike. `complete` only once the session reads back as ended."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return self._answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        actor = caller.person_id
        pending = OperationRecord(
            journal_id(actor, operation_id), END_SESSION, OperationJournalState.PENDING,
            MappingProxyType({_STEP: "pending"}),
            snapshot=MappingProxyType(_snapshot(actor, operation_id, session_id)),
        )
        try:
            recorded = await self._bindings.operation(pending.operation_id)
            if recorded is not None:
                return await self._replay(
                    recorded, pending, operation_id, session_id, observed_at)
            # Ownership is asked here, just before the end, not only when the request arrived.
            listed, live = await list_own_sessions(
                caller, bindings=self._bindings, sessions=self._sessions,
            )
            if listed.status is not OutcomeStatus.COMPLETE or live is None:
                return self._answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            owned = any(item.session_id == session_id for item in live)
            intended = pending if owned else _final(
                pending, OperationOutcome.REJECTED, "no_such_session")
            written = await self._bindings.record_operation(intended)
            if written.status is not OutcomeStatus.COMPLETE:
                return self._answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            # A duplicate of this id may have written first: what is stored is the answer.
            stored = await self._bindings.operation(pending.operation_id)
        except OperationConflictError:
            return self._conflict(operation_id, session_id, observed_at)
        except Exception as exc:  # noqa: BLE001 — nothing was ended
            log.error("end session not attempted: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if stored is None:
            return self._answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if intended is not pending or stored.state is not OperationJournalState.PENDING:
            return await self._replay(stored, pending, operation_id, session_id, observed_at)
        return await self._end_and_read_back(pending, actor, session_id, observed_at)

    async def _end_and_read_back(
        self, pending: OperationRecord, actor: str, session_id: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        """The read-back decides: still live after an attempt is uncertain, it may yet land."""
        try:
            await self._sessions.end_session(external_id=actor, session_id=session_id)
        except Exception as exc:  # noqa: BLE001 — the end may have been sent
            log.error("end session not confirmed: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, None, observed_at)
        if not await self._reads_ended(actor, session_id):
            return self._answer(OperationOutcome.UNCERTAIN, None, observed_at)
        return self._answer_from(await self._recorded_done(pending), observed_at)

    async def get(self, caller: Caller, *, operation_id: str) -> Read[ManagementOperation]:
        """Read back one of the caller's own `management` operations, settling a pending one."""
        observed_at = self._clock()

        def _read(
            outcome: ReadOutcome, payload: ManagementOperation | None = None,
        ) -> Read[ManagementOperation]:
            failed = outcome is ReadOutcome.UNAVAILABLE
            return Read(
                outcome=outcome, payload=payload, observed_at=observed_at, source=_SOURCE,
                scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (),
                complete=not failed,
            )

        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return _read(ReadOutcome.UNAVAILABLE)
        try:
            parsed = UUID(operation_id)
        except ValueError:
            return _read(ReadOutcome.NOTHING_FOUND)
        try:
            record = await self._bindings.operation(journal_id(caller.person_id, parsed))
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("management operation read failed: error=%s", type(exc).__name__)
            return _read(ReadOutcome.UNAVAILABLE)
        if (record is None or record.kind != END_SESSION
                or record.snapshot.get("actor") != caller.person_id):
            return _read(ReadOutcome.NOTHING_FOUND)
        return _read(ReadOutcome.OK, _from_record(await self._settled(record)))
