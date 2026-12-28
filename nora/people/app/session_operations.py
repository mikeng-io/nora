"""The `management` operation «end a session»: a person ends one of their own sessions or
client sign-ins.

People own the kind, so its record is people's operation journal, keyed per actor by the
caller-minted id. The session id and any token stay out of every log line.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Literal, get_args
from uuid import NAMESPACE_URL, UUID, uuid5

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
from nora.domain.authentication import HeldProof
from nora.domain.managed import (
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import list_own_sessions, live_client_sign_ins
from nora.people.app.registry_stage import Effects
from nora.people.domain.first_account import ClaimedFrom
from nora.people.domain.sessions import Issuer, SessionAuthority

log = logging.getLogger("nora.people.session_operations")

END_SESSION = "end_session"
LINK = "link"
_SOURCE = "people.operations"
_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_STEP = "kratos"  # the service that holds what is ended: a session
_CLIENT_STEP = "hydra"  # or a client sign-in

#: Why an operation was refused; `docs/design/web/manage.md` says what the grant ones stand for.
ManagementRejection = Literal[
    "no_such_session", "operation_conflict", "no_such_account", "account_not_linkable",
    "account_not_proved", "second_factor_needed", "no_such_code", "own_code", "no_such_link",
    "stale_revision", "linking_not_set_up", "link_lapsed", "account_brought_in",
    "no_such_proof", "last_proof", "proof_refused",
    "not_allowed", "no_second_factor", "own_management", "no_such_subject", "invalid_statement",
    "subject_without_second_factor", "last_administrator", "own_last_management_action",
    "subject_proofs_unconfirmed",
    "at_host", "unconfirmed", "already_registered", "no_such_place", "no_such_unit", "name_taken",
    "names_a_network", "no_name", "not_empty", "primary", "other_unit", "with_its_server",
    "loses_denial", "opens_history", "not_a_setting", "waiting", "not_removed", "not_possible",
    "not_waiting", "account_taken", "account_restricted", "account_unconfirmed", "account_held",
    "account_unproven",
]
REASONS: Mapping[str, ManagementRejection] = MappingProxyType(
    {reason: reason for reason in get_args(ManagementRejection)})

LinkStanding = Literal["waiting", "linked"]
_STANDING: dict[str, LinkStanding] = {"waiting": "waiting", "linked": "linked"}


@dataclass(frozen=True)
class ReachedAt:
    """What a person needs to open a private chat with Nora on one platform: her number or her
    public name, None where it cannot be told now."""

    platform: str
    account: str | None = None


@dataclass(frozen=True)
class ManagementOperation:
    """One recorded `management` operation as its actor reads it back."""

    id: UUID
    kind: str
    subject: str | None
    outcome: OperationOutcome
    reason: ManagementRejection | None = None
    #: The link request a brought code opened.
    link: str | None = None
    state: LinkStanding | None = None
    #: A link code and when it lapses, in its operation's answers and never in the record.
    code: str | None = field(default=None, repr=False)
    until: datetime | None = None
    #: Which of the asked actions still stand, told once: None when no allow was taken back.
    still: tuple[str, ...] | None = None
    #: What stands for the subject on the resource now, as `statements` names it.
    revision: str | None = None
    #: Where a first account can be written from now, while its holder waits.
    reach: tuple[ReachedAt, ...] | None = None
    #: With it, whether codes are given at all: None until the Nora who gives them answered.
    makes_codes: bool | None = None
    #: Whose chat a claim code came from, told with the answer that asks for it and once after.
    account: ClaimedFrom | None = None
    #: The subject's strong proofs, with the refusal that asks which of them are theirs.
    proofs: tuple[HeldProof, ...] | None = None
    #: What a change of a group, a server or a room does besides, asked about first.
    effects: Effects | None = None
    #: None where nothing was recorded for this request.
    recorded_at: datetime | None = None


def _now_utc() -> datetime:
    return datetime.now(UTC)


def journal_id(actor: str, operation_id: UUID) -> str:
    """The journal key of one actor's operation: two people may mint the same id."""
    raw = json.dumps([actor, str(operation_id)], separators=(",", ":"))
    return "management-operation:" + hashlib.sha256(raw.encode()).hexdigest()


def _snapshot(actor: str, operation_id: UUID, session_id: str) -> dict[str, str]:
    return {"actor": actor, "id": str(operation_id), "subject": session_id}


def link_id(record_id: str) -> str:
    """The id of the link request that a `link` operation opens, so its record can name it."""
    return str(uuid5(NAMESPACE_URL, f"nora:link-request:{record_id}"))


def from_record(record: OperationRecord) -> ManagementOperation:
    """One journal record as its actor reads it back: a record still open is uncertain."""
    pending = record.state is not OperationJournalState.COMPLETE
    return ManagementOperation(
        id=UUID(record.snapshot["id"]),
        kind=record.kind,
        subject=record.snapshot.get("subject"),
        outcome=OperationOutcome.UNCERTAIN if pending else OperationOutcome(record.outcome),
        reason=REASONS.get(record.detail),
        link=(link_id(record.operation_id)
              if record.kind == LINK and record.outcome == OperationOutcome.COMPLETE.value
              else None),
        state=_STANDING.get(record.detail),
        recorded_at=record.recorded_at,
    )


def final_record(
    record: OperationRecord, outcome: OperationOutcome, detail: str, *, step: str = _STEP,
) -> OperationRecord:
    """`record` closed with `outcome`: its one step done, or skipped when nothing applied."""
    done = "done" if outcome is OperationOutcome.COMPLETE else "skipped"
    return replace(
        record, state=OperationJournalState.COMPLETE, steps=MappingProxyType({step: done}),
        outcome=outcome.value, detail=detail,
    )


def answer(
    outcome: OperationOutcome, payload: ManagementOperation | None, observed_at: datetime,
) -> OperationAnswer[ManagementOperation]:
    """A `management` operation's answer; one that failed carries no record."""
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


def operation_read(
    outcome: ReadOutcome, payload: ManagementOperation | None, observed_at: datetime,
) -> Read[ManagementOperation]:
    """The read-back of a `management` operation."""
    failed = outcome is ReadOutcome.UNAVAILABLE
    return Read(
        outcome=outcome, payload=payload, observed_at=observed_at, source=_SOURCE,
        scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed,
    )


class SessionOperations:
    """End a caller's own session or client sign-in, read back that it ended, and read the
    record back."""

    def __init__(
        self,
        *,
        bindings: BindingStore,
        sessions: SessionAuthority,
        issuer: Issuer | None = None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._sessions = sessions
        self._issuer = issuer
        self._clock = clock

    def _conflict(
        self, operation_id: UUID, session_id: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        refused = ManagementOperation(
            operation_id, END_SESSION, session_id, OperationOutcome.REJECTED, "operation_conflict",
        )
        return answer(OperationOutcome.REJECTED, refused, observed_at)

    async def _record_done(
        self, record: OperationRecord, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        """Record the end as done; a record that cannot say so leaves the answer uncertain."""
        final = final_record(
            record, OperationOutcome.COMPLETE, "", step=next(iter(record.steps)))
        try:
            written = await self._bindings.update_operation(final)
        except Exception as exc:  # noqa: BLE001 — the effect stands; the record cannot say so
            log.error("end session record not finished: error=%s", type(exc).__name__)
            written = None
        if written is None or written.status is not OutcomeStatus.COMPLETE:
            return answer(OperationOutcome.UNCERTAIN, None, observed_at)
        return answer(OperationOutcome.COMPLETE, from_record(final), observed_at)

    def _replay(
        self, recorded: OperationRecord, pending: OperationRecord, operation_id: UUID,
        session_id: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        """Answer from what the journal holds for this id: its record, or a conflict."""
        if recorded.kind != END_SESSION or dict(recorded.snapshot) != dict(pending.snapshot):
            return self._conflict(operation_id, session_id, observed_at)
        found = from_record(recorded)
        return answer(found.outcome, found, observed_at)

    async def _holder(self, caller: Caller, subject: str) -> tuple[bool, str | None]:
        """Whether it could be told, and which service holds the caller's own `subject`."""
        listed, live = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions, issuer=self._issuer,
        )
        if listed.status is not OutcomeStatus.COMPLETE or live is None:
            return False, None
        if any(item.session_id == subject for item in live):
            return True, _STEP
        if self._issuer is None or caller.person_id is None:
            return True, None
        _, held = await live_client_sign_ins(
            caller.person_id, bindings=self._bindings, issuer=self._issuer)
        if held is None:
            return False, None
        own = any(item.approval.sign_in_id == subject for item in held)
        return True, _CLIENT_STEP if own else None

    async def end(
        self, caller: Caller, *, operation_id: UUID, session_id: str,
    ) -> OperationAnswer[ManagementOperation]:
        """End `session_id`, a session or a client sign-in, if it is the caller's own; anyone
        else's and an unknown id are refused alike. `complete` only once it reads back as ended."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        actor = caller.person_id
        pending = OperationRecord(
            journal_id(actor, operation_id), END_SESSION, OperationJournalState.PENDING,
            MappingProxyType({_STEP: "pending"}),
            snapshot=MappingProxyType(_snapshot(actor, operation_id, session_id)),
        )
        try:
            recorded = await self._bindings.operation(pending.operation_id)
            if recorded is not None:
                return self._replay(recorded, pending, operation_id, session_id, observed_at)
            # Ownership is asked here, just before the end, not only when the request arrived.
            told, holder = await self._holder(caller, session_id)
            if not told:
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            if holder is not None:
                pending = replace(pending, steps=MappingProxyType({holder: "pending"}))
            intended = pending if holder is not None else final_record(
                pending, OperationOutcome.REJECTED, "no_such_session")
            written = await self._bindings.record_operation(intended)
            if written.status is not OutcomeStatus.COMPLETE:
                return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
            # A duplicate of this id may have written first: what is stored is the answer.
            stored = await self._bindings.operation(pending.operation_id)
        except OperationConflictError:
            return self._conflict(operation_id, session_id, observed_at)
        except Exception as exc:  # noqa: BLE001 — nothing was ended
            log.error("end session not attempted: error=%s", type(exc).__name__)
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if stored is None:
            return answer(OperationOutcome.UNAVAILABLE, None, observed_at)
        if intended is not pending or stored.state is not OperationJournalState.PENDING:
            return self._replay(stored, pending, operation_id, session_id, observed_at)
        return await self._end_and_read_back(stored, actor, session_id, observed_at)

    async def _end_and_read_back(
        self, pending: OperationRecord, actor: str, session_id: str, observed_at: datetime,
    ) -> OperationAnswer[ManagementOperation]:
        """The read-back decides: still live after an attempt is uncertain, it may yet land."""
        try:
            if _CLIENT_STEP in pending.steps:
                ended = await self._client_sign_in_ended(actor, session_id)
            else:
                ended = await self._session_ended(actor, session_id)
        except Exception as exc:  # noqa: BLE001 — the end may have been sent
            log.error("end session not read back: error=%s", type(exc).__name__)
            ended = False
        if not ended:
            return answer(OperationOutcome.UNCERTAIN, None, observed_at)
        return await self._record_done(pending, observed_at)

    async def _session_ended(self, actor: str, session_id: str) -> bool:
        await self._sessions.end_session(external_id=actor, session_id=session_id)
        read, held = await self._sessions.list_sessions(external_id=actor)
        return (read.status is OutcomeStatus.COMPLETE and held is not None
                and all(item.external_id == actor for item in held)
                and not any(item.session_id == session_id and item.active for item in held))

    async def _client_sign_in_ended(self, actor: str, sign_in_id: str) -> bool:
        if self._issuer is None:
            return False
        await self._issuer.end_client_sign_in(sign_in_id=sign_in_id)
        read, held = await self._issuer.client_sign_ins(subject=actor)
        ended = (read.status is OutcomeStatus.COMPLETE and held is not None
                 and all(item.approval.sign_in_id != sign_in_id for item in held))
        if ended:
            try:
                await self._bindings.announce_client_sign_ins(actor)
            except Exception as exc:  # noqa: BLE001 — it ended; an unheard notice changes nothing
                log.warning("an ended client sign-in was not told: %s", type(exc).__name__)
        return ended

    async def get(
        self, caller: Caller, *, operation_id: str,
        kinds: frozenset[str] = frozenset({END_SESSION}),
    ) -> Read[ManagementOperation]:
        """Read back one of the caller's own `management` operations of `kinds`: they share one
        journal, keyed per actor."""
        observed_at = self._clock()
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        try:
            parsed = UUID(operation_id)
        except ValueError:
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        try:
            record = await self._bindings.operation(journal_id(caller.person_id, parsed))
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("management operation read failed: error=%s", type(exc).__name__)
            return operation_read(ReadOutcome.UNAVAILABLE, None, observed_at)
        if (record is None or record.kind not in kinds
                or record.snapshot.get("actor") != caller.person_id):
            return operation_read(ReadOutcome.NOTHING_FOUND, None, observed_at)
        return operation_read(ReadOutcome.OK, from_record(record), observed_at)
