"""What Nora herself knows about strong proofs: which count for a person under all their ids,
and which account the passkey that opened a session came through."""

from __future__ import annotations

import hashlib
import logging
import uuid
from types import MappingProxyType

from nora.domain.access_contract import MANAGEMENT_ACTIONS, Effect, Identity
from nora.domain.authentication import HeldProof
from nora.domain.managed import (
    AccountState,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import PASSKEY_SESSION, passkey_session_id
from nora.people.domain.proofs import ALONE, ProofAuthority
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.proof_records")


def claim_id(*parts: str) -> str:
    """What names a claim on an answer that counts once, without saying what it was."""
    raw = "\x1f".join(parts)
    return "proof-claim:" + hashlib.sha256(raw.encode()).hexdigest()


async def claim_first(bindings: BindingStore, claim: str) -> bool:
    """Whether this call is the first to record `claim`: only one ever is. Raises when it cannot
    be told."""
    try:
        written = await bindings.record_operation(OperationRecord(
            claim, "proof-claim", OperationJournalState.COMPLETE,
            MappingProxyType({}), snapshot=MappingProxyType({"by": uuid.uuid4().hex})))
    except OperationConflictError:
        return False
    if written.status is not OutcomeStatus.COMPLETE:
        raise RuntimeError("a claim could not be recorded")
    return True


async def holds_management(
    bindings: BindingStore, statements: StatementRecord, person_id: str,
) -> bool | None:
    """Whether the record allows any id of theirs a management action; None when unread. One
    denied elsewhere or not published yet counts: it may be in force the moment after."""
    try:
        ids = await bindings.identity_ids(person_id)
        # ponytail: reads every statement, as each publish does; by person when it shows.
        found = await statements.all_statements()
    except Exception as exc:  # noqa: BLE001 — unknown, and told as that
        log.error("management actions unread: error=%s", type(exc).__name__)
        return None
    if not ids:
        return None
    return any(
        statement.effect is Effect.ALLOW and statement.action in MANAGEMENT_ACTIONS
        and isinstance(statement.subject, Identity) and statement.subject.id in ids
        for statement in found)


async def held_by(
    bindings: BindingStore, proofs: ProofAuthority, person_id: str,
) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
    """A person's strong proofs, oldest first. What a retired former id still holds opens
    nothing and does not count; a suspended person's own proofs do."""
    ids = await bindings.identity_ids(person_id)
    if not ids:
        return unavailable("person-unread"), None
    found: list[HeldProof] = []
    for external_id in ids:
        outcome, held = await proofs.held(external_id)
        if held is not None:
            found.extend(p for p in held if p.usable or external_id == ids[0])
        elif external_id == ids[0] or outcome.status is not OutcomeStatus.DENIED:
            return outcome, None  # only a former id may be one the service never had
    return complete(), tuple(sorted(found, key=lambda proof: (proof.added_at, proof.id)))


async def record_passkey_session(
    bindings: BindingStore, session_id: str, proof: HeldProof,
) -> None:
    """Remember what the passkey that opened a session was added through."""
    if proof.account is None:
        return
    written = await bindings.record_operation(OperationRecord(
        passkey_session_id(session_id), PASSKEY_SESSION, OperationJournalState.COMPLETE,
        MappingProxyType({}), detail=proof.account))
    if written.status is not OutcomeStatus.COMPLETE:
        raise RuntimeError("what opened a session could not be recorded")


async def still_counts(bindings: BindingStore, proof: HeldProof) -> bool:
    """Whether a proof is still a way in: one goes with the account it was added through, even
    before the unlink has reached the service that holds it."""
    return proof.account is None or await account_counts(bindings, proof.account)


async def account_counts(bindings: BindingStore, account_id: str) -> bool:
    """Whether what came through this account still does."""
    if account_id == ALONE:
        return True
    record = await bindings.account_record(account_id)
    return record is not None and record.state is AccountState.BOUND
