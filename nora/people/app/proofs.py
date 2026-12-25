"""A person's own strong proofs: reading, adding and removing them, and proving with one
(`docs/design/web/sign-in.md`). Everything here is about the caller; nobody else is ever named.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Literal
from uuid import UUID

from nora.domain.api import (
    Caller,
    CallerKind,
    FreshProofStep,
    MissingProof,
    OperationAnswer,
    OperationOutcome,
)
from nora.domain.authentication import HeldProof, OpenedSession, ProofCeremony, ProofKind
from nora.domain.changes import Change, management_notice
from nora.domain.managed import (
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import account_of_session, active_canonical_person
from nora.people.app.fresh_proof import FreshProof, FreshProofUnavailableError
from nora.people.app.host_proofs import use_host_code, waiting_code
from nora.people.app.own_operations import Applied, submit_own
from nora.people.app.proof_records import (
    account_counts,
    held_by,
    holds_management,
    record_passkey_session,
    still_counts,
)
from nora.people.app.session_operations import ManagementOperation
from nora.people.app.sign_in import CodeSignIn
from nora.people.domain.proofs import (
    ProofAuthority,
    options_for,
    owner_checked,
    owner_checked_at_creation,
)
from nora.people.domain.sessions import SessionAuthority
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.proofs")

ADD_PROOF = "add_proof"
REMOVE_PROOF = "remove_proof"
PROOF_KINDS = frozenset({ADD_PROOF, REMOVE_PROOF})

#: A code is six digits, so guessing has to end: this many tries in each stretch of time.
_TRIES, _STRETCH_SECONDS = 5, 900
#: Longer than Kratos takes one code for, so a code seen over a shoulder is spent already.
_CODE_SECONDS = 120


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class OpenedCeremony:
    """A ceremony to add a proof, or the fresh proof the person must give first."""

    outcome: Outcome
    ceremony: ProofCeremony | None = None
    missing: MissingProof | None = None


@dataclass(frozen=True)
class ProvedAgain:
    """Until when the proof just given is fresh, or what would do instead of it."""

    outcome: Outcome
    until: datetime | None = None
    missing: MissingProof | None = None


@dataclass(frozen=True)
class OwnProof:
    """One of the caller's proofs, and whether they may remove it: None when that is unread."""

    proof: HeldProof
    removable: bool | None = True
    reason: Literal["last_proof"] | None = None


class OwnProofs:
    """The caller's strong proofs, and signing in or proving again with one."""

    def __init__(
        self, *, bindings: BindingStore, proofs: ProofAuthority, statements: StatementRecord,
        sessions: SessionAuthority, fresh_proof: FreshProof, portal_origin: str,
        providers: tuple[str, ...] = (),
        tell: Callable[[Change], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings = bindings
        self._proofs = proofs
        self._statements = statements
        self._sessions = sessions
        self._fresh_proof = fresh_proof
        self._origin = portal_origin
        self.providers = providers
        self._tell = tell
        self._clock = clock

    # ------------------------------------------------------------------ signing in

    def _for_portal(self, ceremony: ProofCeremony) -> ProofCeremony | None:
        if ceremony.options is None:
            return None
        options = options_for(ceremony.options, origin=self._origin)
        return None if options is None else replace(ceremony, options=options)

    async def open_sign_in(self) -> tuple[Outcome, ProofCeremony | None]:
        """A ceremony for whoever is there, or denied where the portal has no passkeys."""
        outcome, ceremony = await self._proofs.open_sign_in()
        if ceremony is None:
            return outcome, None
        given = self._for_portal(ceremony)
        return (denied("not-offered"), None) if given is None else (complete(), given)

    async def sign_in(
        self, *, ceremony: str, assertion: Mapping[str, Any],
    ) -> tuple[Outcome, OpenedSession | None]:
        """Open a session for the person whose passkey answered. Every refusal is one word, so
        nothing tells an unknown passkey from a wrong, old or used answer."""
        if not owner_checked(assertion["response"]["authenticatorData"]):
            return denied("refused"), None
        return await self._kept(ceremony, assertion)

    async def _kept(
        self, ceremony: str, assertion: Mapping[str, Any], *, person_id: str | None = None,
    ) -> tuple[Outcome, OpenedSession | None]:
        """The session the passkey's answer opens, ended again when `_check` refuses it."""
        outcome, opened = await self._proofs.sign_in(ceremony, assertion)
        if opened is None:
            return outcome, None
        kept = False
        try:
            outcome = await self._check(opened, ceremony, assertion["rawId"], person_id)
            kept = outcome.status is OutcomeStatus.COMPLETE
            return outcome, opened if kept else None
        finally:
            if not kept:  # a cancelled request included
                await self._end(opened)

    async def _check(
        self, opened: OpenedSession, ceremony: str, credential: str, person_id: str | None,
    ) -> Outcome:
        # Kratos takes one answer several times at once, and its flow id in several spellings:
        # the first one here wins.
        if not await self._claim(_claim_id("ceremony", uuid.UUID(ceremony).hex)):
            return denied("refused")
        holder = opened.session.external_id
        if not holder:
            return denied("refused")
        verdict, person = await active_canonical_person(self._bindings, holder)
        if verdict in (Verdict.DENIED, Verdict.UNKNOWN_SCOPE):
            return denied("refused")
        if verdict is not Verdict.ALLOWED or person is None:
            return unavailable("person-unread")
        if person_id is not None and person.person_id != person_id:
            return denied("refused")
        _, proof = await self._proofs.passkey_of(holder, credential)
        if proof is None:
            return unavailable("passkey-unread")
        if not await still_counts(self._bindings, proof):
            return denied("refused")
        await record_passkey_session(self._bindings, opened.session.session_id, proof)
        return complete()

    async def _end(self, opened: OpenedSession) -> None:
        ended = await self._proofs.end_session(opened.token)
        if ended.status is not OutcomeStatus.COMPLETE:
            log.error("ending a session nobody keeps failed: %s", ended.status.value)

    # ------------------------------------------------------------------ proving again

    async def _proved(
        self, caller: Caller, *, strong: bool, check: Callable[[str], Awaitable[Outcome]],
    ) -> ProvedAgain:
        """Renew the caller's own session once `check` holds for them; no other is opened."""
        person_id, proved_at = _person(caller), self._clock()
        if person_id is None or caller.session_id is None:
            return ProvedAgain(denied("refused"))
        outcome = await check(person_id)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return ProvedAgain(outcome)
        until = await self._fresh_proof.renew(caller, strong=strong, proved_at=proved_at)
        return ProvedAgain(complete(), until)

    async def prove_by_code(
        self, caller: Caller, *, challenge_id: str, code: str, codes: CodeSignIn,
    ) -> ProvedAgain:
        """Prove again with a code sent to an account of the caller's own. Whoever has set up a
        strong proof is told to give that, and the code is not used up."""
        person_id = _person(caller)
        if person_id is None:
            return ProvedAgain(denied("refused"))
        needed = await self._fresh_proof.needed(person_id)
        if needed.step is not FreshProofStep.SIGN_IN:
            return ProvedAgain(denied("fresh-proof-required"), missing=needed)

        async def _check(owner: str) -> Outcome:
            outcome, verified = await codes.check(challenge_id=challenge_id, code=code)
            if verified is None:
                return outcome
            return complete() if verified.person_id == owner else denied("refused")

        return await self._proved(caller, strong=False, check=_check)

    async def prove_by_passkey(
        self, caller: Caller, *, ceremony: str, assertion: Mapping[str, Any],
    ) -> ProvedAgain:
        """Prove again with a passkey of the caller's own; somebody else's is refused."""
        if not owner_checked(assertion["response"]["authenticatorData"]):
            return ProvedAgain(denied("refused"))

        async def _check(owner: str) -> Outcome:
            outcome, opened = await self._kept(ceremony, assertion, person_id=owner)
            if opened is not None:  # Kratos opens one to say whose passkey it is
                await self._end(opened)
            return outcome

        return await self._proved(caller, strong=True, check=_check)

    async def prove_by_second_factor(self, caller: Caller, *, code: str) -> ProvedAgain:
        """Prove again with the caller's second factor. A code counts once, and tries end; both
        are refused as a wrong code is."""
        async def _check(owner: str) -> Outcome:
            async with self._bindings.person_lock(owner):
                return await self._second_factor_shown(owner, code)

        return await self._proved(caller, strong=True, check=_check)

    async def prove_by_host_code(self, caller: Caller, *, code: str) -> ProvedAgain:
        """Prove again with a code made at the host, for whoever holds no strong proof. Each code
        takes a few tries, and whoever holds a proof is refused as a wrong code is."""
        async def _check(owner: str) -> Outcome:
            async with self._bindings.person_lock(owner):
                outcome, held = await held_by(self._bindings, self._proofs, owner)
                if held is None:
                    return outcome
                now = self._clock()
                waiting = await waiting_code(self._bindings, owner, now=now)
                if held or waiting is None:
                    return denied("refused")
                free = await self._free_try(owner, "host-try", waiting)
                if free is None:
                    return denied("refused")
                await self._claim(free)
                used = await use_host_code(self._bindings, owner, code, waiting=waiting)
                return complete() if used else denied("refused")

        return await self._proved(caller, strong=True, check=_check)

    async def _second_factor_shown(self, owner: str, code: str) -> Outcome:
        """Under the person's lock: tries count one by one, and only once Kratos answered."""
        outcome, held = await held_by(self._bindings, self._proofs, owner)
        if held is None:
            return outcome
        app = next((p for p in held if p.kind == "second_factor"), None)
        if app is None or not await still_counts(self._bindings, app):
            return denied("refused")
        now = int(self._clock().timestamp())
        free = await self._free_try(owner, "try", str(now // _STRETCH_SECONDS))
        if free is None or await self._code_used(owner, code, now):
            return denied("refused")
        answered = await self._proofs.prove_second_factor(app.holder, code)
        if answered.status in (OutcomeStatus.COMPLETE, OutcomeStatus.DENIED):
            await self._claim(free)
        if answered.status is OutcomeStatus.COMPLETE:
            await self._claim(_code_id(owner, code, now // _CODE_SECONDS))
        return answered

    async def _free_try(self, person_id: str, *of: str) -> str | None:
        for number in range(_TRIES):
            claim = _claim_id(person_id, *of, str(number))
            if await self._bindings.operation(claim) is None:
                return claim
        return None

    async def _code_used(self, person_id: str, code: str, now: int) -> bool:
        for stretch in (now // _CODE_SECONDS, now // _CODE_SECONDS - 1):
            if await self._bindings.operation(_code_id(person_id, code, stretch)) is not None:
                return True
        return False

    async def _claim(self, claim_id: str) -> bool:
        """Whether this call is the first to record `claim_id`: only one ever is."""
        try:
            written = await self._bindings.record_operation(OperationRecord(
                claim_id, "proof-claim", OperationJournalState.COMPLETE,
                MappingProxyType({}), snapshot=MappingProxyType({"by": uuid.uuid4().hex})))
        except OperationConflictError:
            return False
        if written.status is not OutcomeStatus.COMPLETE:
            raise RuntimeError("a claim could not be recorded")
        return True

    # ------------------------------------------------------------------ holding them

    async def own(self, caller: Caller) -> tuple[Outcome, tuple[OwnProof, ...] | None]:
        """The caller's strong proofs, each with whether it may go, released only while they are
        still who they were."""
        person_id = _person(caller)
        if person_id is None:
            return unavailable("non-person-caller"), None
        outcome, held = await held_by(self._bindings, self._proofs, person_id)
        if held is None:
            return unavailable(outcome.detail or "proofs-unread"), None
        kept = await self._keeps_last(person_id, held)
        verdict, _ = await active_canonical_person(self._bindings, person_id)
        if verdict is not Verdict.ALLOWED:
            return unavailable("caller-changed"), None

        def _own(proof: HeldProof) -> OwnProof:
            if len(held) > 1 or kept is False:
                return OwnProof(proof)
            return OwnProof(proof, None if kept is None else False,
                            "last_proof" if kept else None)

        return complete(), tuple(_own(proof) for proof in held)

    async def open_new(self, caller: Caller, *, kind: ProofKind) -> OpenedCeremony:
        """A ceremony that adds a proof of `kind`. It is asked for with fresh proof already, so
        no device makes a passkey that is then refused."""
        person_id = _person(caller)
        if person_id is None:
            return OpenedCeremony(denied("refused"))
        if (missing := await self._fresh_proof.missing_step(caller)) is not None:
            return OpenedCeremony(denied("fresh-proof-required"), missing=missing)
        if kind == "second_factor":
            outcome, held = await held_by(self._bindings, self._proofs, person_id)
            if held is None:
                return OpenedCeremony(outcome)
            if any(proof.kind == "second_factor" for proof in held):
                return OpenedCeremony(denied("already-set-up"))
        outcome, ceremony = await self._proofs.open_new(person_id, kind)
        if ceremony is None:
            return OpenedCeremony(outcome)
        given = self._for_portal(ceremony) if kind == "passkey" else ceremony
        if given is None:
            return OpenedCeremony(unavailable("not-offered"))
        return OpenedCeremony(complete(), given)

    async def add(
        self, caller: Caller, *, operation_id: UUID, ceremony: str,
        answer: Mapping[str, Any] | str, label: str | None = None,
    ) -> OperationAnswer[ManagementOperation]:
        """Finish a ceremony; `complete` only once the new proof reads back. It stands even if
        what Nora keeps beside it, the person's word and the account this session came through,
        could not be kept; then it goes with the next account that is unlinked."""
        async def _apply(person_id: str) -> Applied:
            if isinstance(answer, Mapping) and not owner_checked_at_creation(
                    answer["response"]["attestationObject"]):
                return OperationOutcome.REJECTED, "proof_refused"
            if not await self._still_proved(caller):
                return OperationOutcome.UNAVAILABLE, None
            through = None if caller.session_id is None else await account_of_session(
                self._bindings, caller.session_id)
            if through is not None and not await account_counts(self._bindings, through):
                return OperationOutcome.REJECTED, "proof_refused"  # unlinked meanwhile
            _, before = await self._proofs.held(person_id)
            if before is None:
                return OperationOutcome.UNAVAILABLE, None
            added = await self._proofs.add(person_id, ceremony, answer)
            if added.status is OutcomeStatus.DENIED:
                return OperationOutcome.REJECTED, "proof_refused"
            if added.status is OutcomeStatus.UNAVAILABLE:
                return OperationOutcome.UNAVAILABLE, None
            if isinstance(answer, str):  # it set the app up, and is no proof on top of that
                now = int(self._clock().timestamp())
                await self._claim(_code_id(person_id, answer, now // _CODE_SECONDS))
            _, after = await self._proofs.held(person_id)
            new = {p.id for p in after or ()} - {p.id for p in before}
            if not new:
                return OperationOutcome.UNCERTAIN, None
            noted = await self._proofs.describe(
                person_id, new.pop(), label=label, account=through)
            if noted.status is not OutcomeStatus.COMPLETE:
                log.error("what belongs to a new proof was not kept: %s", noted.status.value)
            return OperationOutcome.COMPLETE, None

        return await self._told(caller, await submit_own(
            caller, kind=ADD_PROOF, operation_id=operation_id, subject=ceremony, apply=_apply,
            bindings=self._bindings, observed_at=self._clock()))

    async def _still_proved(self, caller: Caller) -> bool:
        """Whether a proof is fresh at this change's turn: a management action may have come."""
        try:
            return await self._fresh_proof.missing_step(caller) is None
        except FreshProofUnavailableError:
            return False

    async def remove(
        self, caller: Caller, *, operation_id: UUID, proof_id: str,
    ) -> OperationAnswer[ManagementOperation]:
        """Remove one of the caller's proofs, and end their other sessions: one may have been
        opened with it. Somebody else's reads as one that does not exist, and whoever holds a
        management action keeps their last one."""
        async def _apply(person_id: str) -> Applied:
            _, held = await held_by(self._bindings, self._proofs, person_id)
            if held is None:
                return OperationOutcome.UNAVAILABLE, None
            named = next((proof for proof in held if proof.id == proof_id), None)
            if named is None:
                return OperationOutcome.REJECTED, "no_such_proof"
            kept = await self._keeps_last(person_id, held)
            if kept is None:
                return OperationOutcome.UNAVAILABLE, None
            if kept:
                return OperationOutcome.REJECTED, "last_proof"
            removed = await self._proofs.remove(named.holder, proof_id)
            _, after = await self._proofs.held(named.holder)
            if after is None:
                return OperationOutcome.UNCERTAIN, None
            if any(proof.id == proof_id for proof in after):
                return (OperationOutcome.UNCERTAIN
                        if removed.status in (OutcomeStatus.COMPLETE, OutcomeStatus.INCOMPLETE)
                        else OperationOutcome.UNAVAILABLE), None
            if not await self._only_this_session(caller, person_id):
                return OperationOutcome.UNCERTAIN, None
            return OperationOutcome.COMPLETE, None

        return await self._told(caller, await submit_own(
            caller, kind=REMOVE_PROOF, operation_id=operation_id, subject=proof_id,
            apply=_apply, bindings=self._bindings, observed_at=self._clock()))

    async def _told(
        self, caller: Caller, answer: OperationAnswer[ManagementOperation],
    ) -> OperationAnswer[ManagementOperation]:
        """Tell the person's open pages of what changed, or may have."""
        if self._tell is not None and caller.person_id is not None and answer.outcome in (
                OperationOutcome.COMPLETE, OperationOutcome.UNCERTAIN):
            try:
                await self._tell(management_notice("proofs", person=caller.person_id))
            except Exception as exc:  # noqa: BLE001 — the change stands; a page reads it later
                log.error("a change of proofs was not told: error=%s", type(exc).__name__)
        return answer

    async def _only_this_session(self, caller: Caller, person_id: str) -> bool:
        """End every session of the person but the one asking; whether none is left."""
        _, live = await self._sessions.list_sessions(external_id=person_id)
        if live is None:
            return False
        ended = True
        for session in live:
            if session.session_id != caller.session_id:
                outcome = await self._sessions.end_session(
                    external_id=person_id, session_id=session.session_id)
                ended &= outcome.status is OutcomeStatus.COMPLETE
        return ended

    async def _keeps_last(self, person_id: str, held: tuple[HeldProof, ...]) -> bool | None:
        """Whether one proof is left and must stay; None when that cannot be read."""
        if len(held) != 1:
            return False
        return await holds_management(self._bindings, self._statements, person_id)


def _person(caller: Caller) -> str | None:
    return caller.person_id if caller.kind is CallerKind.PERSON else None


def _claim_id(*parts: str) -> str:
    raw = "\x1f".join(parts)
    return "proof-claim:" + hashlib.sha256(raw.encode()).hexdigest()


def _code_id(person_id: str, code: str, stretch: int) -> str:
    return _claim_id(person_id, "code", code, str(stretch))
