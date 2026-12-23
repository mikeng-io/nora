"""The end of an unlink: the strong proofs added through the account go with it.

It is the unlink's last journaled step and runs outside the shared lock, because the service
that holds the proofs may be slow or away; until it is done the unlink is incomplete.
"""

from __future__ import annotations

import logging

from nora.domain.authentication import HeldProof
from nora.domain.identity import Identifier
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    complete,
    unavailable,
)
from nora.domain.managed_ports import BindingStore
from nora.people.app.managed_ops import _fail, _finish, _ident_from, _pending, _step_done
from nora.people.app.proof_records import account_counts, held_by, holds_management
from nora.people.domain.proofs import ALONE, ProofAuthority
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.unlinked_proofs")

UNLINK_STEPS = ("binding", "sessions", "readback", "proofs")
#: How an unlink's outcome says that a proof stayed, before the proof's id.
PROOF_STAYS = "last_proof_stays"


class UnlinkedProofs:
    """Takes the proofs of an unlinked account, but never an administrator's last one."""

    def __init__(
        self, bindings: BindingStore, statements: StatementRecord, proofs: ProofAuthority,
    ) -> None:
        self._bindings = bindings
        self._statements = statements
        self._proofs = proofs

    async def finish(self, record: OperationRecord) -> Outcome:
        """Take the last step of this unlink and close its journal. Its outcome names the proof
        that stayed, as `last_proof_stays:<id>`."""
        try:
            outcome = await self._take(record)
        except Exception as exc:  # noqa: BLE001 — the next pass takes it up again
            log.error("proofs of an unlinked account not taken: error=%s", type(exc).__name__)
            outcome = unavailable("proofs-unfinished")
        if outcome.status is not OutcomeStatus.COMPLETE:
            return await _fail(self._bindings, record, outcome)
        await _step_done(self._bindings, record, "proofs")
        await _finish(self._bindings, record, OperationJournalState.COMPLETE, "complete",
                      outcome.detail)
        return outcome

    async def finish_left(self) -> tuple[OperationRecord, ...]:
        """Finish every unlink that has only this step left."""
        finished: list[OperationRecord] = []
        for record in await self._bindings.incomplete_operations():
            if record.kind != "unlink_account" or any(
                    _pending(record, step) for step in UNLINK_STEPS[:-1]):
                continue
            if (await self.finish(record)).status is OutcomeStatus.COMPLETE:
                closed = await self._bindings.operation(record.operation_id)
                finished.extend(() if closed is None else (closed,))
        return tuple(finished)

    async def _take(self, record: OperationRecord) -> Outcome:
        person_id = await self._bindings.canonical_person(record.snapshot["expected_person"])
        if person_id is None:
            return unavailable("person-unread")
        async with self._bindings.person_lock(person_id):
            outcome, held = await held_by(self._bindings, self._proofs, person_id)
            if held is None:
                return outcome
            going = [p for p in held if p.account is None
                     or not await account_counts(self._bindings, p.account)]
            stays = await self._stays(person_id, going, _ident_from(
                record.snapshot["account"])) if len(going) == len(held) else None
            if stays is not None:
                kept = await self._proofs.describe(stays.holder, stays.id, account=ALONE)
                if kept.status is not OutcomeStatus.COMPLETE:
                    return kept
            for proof in going:
                if proof is not stays:
                    await self._proofs.remove(proof.holder, proof.id)
            outcome, after = await held_by(self._bindings, self._proofs, person_id)
            if after is None:
                return outcome
            gone = {proof.id for proof in going if proof is not stays}
            if gone & {proof.id for proof in after}:
                return unavailable("proofs-still-held")
        return complete("" if stays is None else f"{PROOF_STAYS}:{stays.id}")

    async def _stays(
        self, person_id: str, going: list[HeldProof], unlinked: Identifier,
    ) -> HeldProof | None:
        """The one that stays when all would go: the newest from elsewhere, else the newest."""
        if not going or await holds_management(
                self._bindings, self._statements, person_id) is False:
            return None
        # Whoever took the unlinked account over may have added one through it.
        through = {proof.id for proof in going if await self._is_of(proof, unlinked)}
        return max(going, key=lambda proof: (proof.id not in through, proof.added_at, proof.id))

    async def _is_of(self, proof: HeldProof, account: Identifier) -> bool:
        record = None if proof.account is None else await self._bindings.account_record(
            proof.account)
        return record is not None and account in record.identifiers
