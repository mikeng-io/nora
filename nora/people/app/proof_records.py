"""What Nora herself keeps about strong proofs: every id of a person read for them, which
account a session came through, and when a proof was last used."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from types import MappingProxyType

from nora.domain.access_contract import MANAGEMENT_ACTIONS, Effect, Identity
from nora.domain.authentication import (
    HeldProof,
)
from nora.domain.managed import (
    AccountState,
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.authentication import SESSION_ISSUER, authentication_id
from nora.people.domain.proofs import (
    ALONE,
    ProofAuthority,
)
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.proof_records")

_SESSION, _USED = "passkey-session", "proof-used"


def _id(kind: str, name: str) -> str:
    return f"{kind}:{hashlib.sha256(name.encode()).hexdigest()}"


async def _write(bindings: BindingStore, kind: str, name: str, detail: str) -> None:
    record = OperationRecord(_id(kind, name), kind, OperationJournalState.COMPLETE,
                             MappingProxyType({}), detail=detail)
    await bindings.record_operation(record)
    if (await bindings.update_operation(record)).status is not OutcomeStatus.COMPLETE:
        raise RuntimeError(f"{kind} could not be recorded")


async def _read(bindings: BindingStore, kind: str, name: str) -> str | None:
    record = await bindings.operation(_id(kind, name))
    return None if record is None else record.detail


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
    """The strong proofs of a person under every id they ever had, oldest first."""
    ids = await bindings.identity_ids(person_id)
    if not ids:
        return unavailable("person-unread"), None
    found: list[HeldProof] = []
    for external_id in ids:
        outcome, held = await proofs.held(external_id)
        if held is not None:
            found.extend(held)
        elif external_id == ids[0] or outcome.status is not OutcomeStatus.DENIED:
            return outcome, None  # only a former id may be one the service never had
    return complete(), tuple(sorted(found, key=lambda proof: (proof.added_at, proof.id)))


async def session_account(bindings: BindingStore, session_id: str) -> str | None:
    """The account a session came through: its own when a code or a provider opened it, the
    passkey's when a passkey did; None when nothing says."""
    opened = await bindings.operation(authentication_id(SESSION_ISSUER, session_id))
    if opened is not None:
        return str(opened.snapshot["binding"]["account_id"])
    return await _read(bindings, _SESSION, session_id)


async def record_passkey_session(
    bindings: BindingStore, session_id: str, proof: HeldProof,
) -> None:
    """Remember what the passkey that opened a session was added through."""
    if proof.account is not None:
        await _write(bindings, _SESSION, session_id, proof.account)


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


async def mark_used(bindings: BindingStore, proof_id: str, at: datetime) -> None:
    """Remember when a proof was last shown."""
    await _write(bindings, _USED, proof_id, at.astimezone(UTC).isoformat())


async def last_used(bindings: BindingStore, proof: HeldProof) -> tuple[bool, datetime]:
    """Orders proofs by how recently they were shown; one never shown comes before, by age."""
    at = await _read(bindings, _USED, proof.id)
    return (False, proof.added_at) if at is None else (True, datetime.fromisoformat(at))
