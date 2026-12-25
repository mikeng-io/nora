"""Fresh proof: a proof of control made moments ago, asked before an act a borrowed device
must not perform (`docs/design/web/sign-in.md#fresh-proof`).

Whoever has set up a second factor or a passkey proves themselves with it, others with a code.
Kratos dates each proof a session began with and Nora each one given again within it, so a
code from a moment ago never stands in for a second factor used long ago."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from nora.domain.api import Caller, CallerKind, FreshProofStep, MissingProof, ProofWay
from nora.domain.authentication import SessionProof
from nora.domain.managed import OperationJournalState, OperationRecord, OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import list_own_sessions
from nora.people.app.proof_records import holds_management
from nora.people.domain.sessions import SessionAuthority
from nora.people.domain.statement_record import StatementRecord

# How far Kratos's clock may run ahead of Nora's. A proof dated further ahead is not
# believed, and the window is shortened by the same amount so skew never lengthens it.
_CLOCK_SKEW = timedelta(seconds=5)

_RENEWAL = "fresh-proof"


class FreshProofUnavailableError(RuntimeError):
    """Raised when whether a proof is fresh cannot be checked: it is never waived."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _renewal_id(session_id: str, *, strong: bool) -> str:
    raw = f"{session_id}\x1f{'strong' if strong else 'code'}"
    return f"{_RENEWAL}:{hashlib.sha256(raw.encode()).hexdigest()}"


async def proved_again(bindings: BindingStore, session_id: str) -> tuple[SessionProof, ...]:
    """The proofs given again within a session, beside those it began with."""
    found: list[SessionProof] = []
    for strong in (True, False):
        record = await bindings.operation(_renewal_id(session_id, strong=strong))
        if record is not None:
            found.append(SessionProof(
                datetime.fromisoformat(record.detail), second_factor=strong))
    return tuple(found)


class FreshProof:
    """Answers which proof, if any, a person caller must give before an act needing fresh proof,
    and records one given again within their session."""

    def __init__(
        self,
        *,
        bindings: BindingStore,
        sessions: SessionAuthority,
        statements: StatementRecord,
        window: timedelta,
        codes: bool = True,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        if window <= _CLOCK_SKEW:
            raise ValueError("the fresh proof window must be longer than the clock skew")
        self._bindings = bindings
        self._sessions = sessions
        self._statements = statements
        self._codes = codes
        self._window = window
        self._clock = clock

    async def needed(self, person_id: str) -> MissingProof:
        """Every proof that would do for this person, whether or not one is fresh. A strong proof
        rules a code out, and so does a management action."""
        held = await self._strong(person_id)
        if not held:
            manages = await holds_management(self._bindings, self._statements, person_id)
            if manages is None:
                raise FreshProofUnavailableError("management-actions-unread")
            if not manages:
                return MissingProof(
                    FreshProofStep.SIGN_IN, (ProofWay.CODE,) if self._codes else ())
        steps = tuple(way for way in (ProofWay.PASSKEY, ProofWay.SECOND_FACTOR) if way in held)
        if not steps:
            return MissingProof(
                FreshProofStep.SECOND_FACTOR, (ProofWay.HOST_CODE,), "set_up_at_host")
        return MissingProof(FreshProofStep.SECOND_FACTOR, steps)

    async def _strong(self, person_id: str) -> set[str]:
        """The kinds set up under every id of theirs, but for what a retired one still holds."""
        ids = await self._bindings.identity_ids(person_id)
        if not ids:
            raise FreshProofUnavailableError("person-unread")
        held: set[str] = set()
        for external_id in ids:
            outcome, strong = await self._sessions.strong_proofs(external_id=external_id)
            if strong is not None:
                held |= strong.kinds if strong.active or external_id == ids[0] else set()
            elif external_id == ids[0] or outcome.status is not OutcomeStatus.DENIED:
                raise FreshProofUnavailableError(outcome.detail or "strong-proofs-unread")
        return held

    async def renew(self, caller: Caller, *, strong: bool, proved_at: datetime) -> datetime:
        """Record that the caller proved themselves again in this very session, and answer until
        when that is fresh. Only the session it was given in ever carries it."""
        if caller.session_id is None:
            raise FreshProofUnavailableError("no-session")
        record = OperationRecord(
            _renewal_id(caller.session_id, strong=strong), _RENEWAL,
            OperationJournalState.COMPLETE, MappingProxyType({}), detail=proved_at.isoformat())
        await self._bindings.record_operation(record)
        written = await self._bindings.update_operation(record)
        if written.status is not OutcomeStatus.COMPLETE:
            raise FreshProofUnavailableError("renewal-unrecorded")
        return proved_at + self._window - _CLOCK_SKEW

    async def missing_step(self, caller: Caller) -> MissingProof | None:
        """`None` when the caller's session carries a fresh enough proof, else what would do.
        Raises `FreshProofUnavailableError` when Kratos or the caller cannot be read."""
        if caller.kind is not CallerKind.PERSON or caller.person_id is None:
            raise FreshProofUnavailableError("non-person-caller")
        needed = await self.needed(caller.person_id)
        if caller.session_id is None:
            return needed
        listed, live = await list_own_sessions(
            caller, bindings=self._bindings, sessions=self._sessions,
        )
        if listed.status is not OutcomeStatus.COMPLETE or live is None:
            raise FreshProofUnavailableError(listed.detail or "sessions-unread")
        session = next(item for item in live if item.session_id == caller.session_id)
        if not session.proofs:
            raise FreshProofUnavailableError("session-proofs-unlisted")
        proofs = (*session.proofs, *await proved_again(self._bindings, caller.session_id))
        now = self._clock()
        if any(proof.completed_at > now + _CLOCK_SKEW for proof in proofs):
            raise FreshProofUnavailableError("proof-dated-in-the-future")
        since = now - self._window + _CLOCK_SKEW
        if any(
            proof.completed_at >= since
            and (proof.second_factor or needed.step is FreshProofStep.SIGN_IN)
            for proof in proofs
        ):
            return None
        return needed
