"""A person's strong proofs as whoever runs Nora looks after them at the host
(docs/design/web/sign-in.md, «At the host»): see them, remove one, and give the person a host
code, which counts once as a fresh strong proof so that they can set up their next one."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from nora.domain.authentication import HeldProof
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.people.app.managed_ops import end_every_sign_in
from nora.people.app.proof_records import held_by
from nora.people.domain.proofs import ProofAuthority

#: How long a host code may wait to be typed.
LASTS = timedelta(minutes=10)
#: Read out over a phone: no letter that sounds or looks like a digit.
_LETTERS, _LENGTH = "ABCDEFGHJKMNPQRSTUVWXYZ23456789", 10
_USED = "used"


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _record_id(person_id: str) -> str:
    return "host-code:" + hashlib.sha256(person_id.encode()).hexdigest()


def _digest(person_id: str, code: str) -> str:
    typed = "".join(letter for letter in code.upper() if letter.isalnum())
    return hashlib.sha256(f"{person_id}\x1f{typed}".encode()).hexdigest()


async def _keep(bindings: BindingStore, person_id: str, detail: str) -> bool:
    record = OperationRecord(_record_id(person_id), "host-code", OperationJournalState.COMPLETE,
                             MappingProxyType({}), detail=detail)
    await bindings.record_operation(record)
    return (await bindings.update_operation(record)).status is OutcomeStatus.COMPLETE


async def use_host_code(
    bindings: BindingStore, person_id: str, code: str, *, now: datetime,
) -> bool:
    """Whether `code` is the one that waits for this person; it is used up by that. The caller
    holds their lock and counts the tries."""
    record = await bindings.operation(_record_id(person_id))
    if record is None or record.detail == _USED:
        return False
    until, _, digest = record.detail.partition(" ")
    if (now >= datetime.fromisoformat(until)
            or not hmac.compare_digest(digest, _digest(person_id, code))):
        return False
    if not await _keep(bindings, person_id, _USED):
        raise RuntimeError("a host code could not be used up")
    return True


class HostProofs:
    """What the operator does at the host, each for one person and recorded with who did it."""

    def __init__(
        self, *, bindings: BindingStore, proofs: ProofAuthority, registry: IdentityRegistry,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings, self._proofs, self._registry = bindings, proofs, registry
        self._clock = clock

    async def held(self, person_id: str) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
        return await held_by(self._bindings, self._proofs, person_id)

    async def remove(self, person_id: str, proof_id: str, *, by: str) -> Outcome:
        """Remove one, the last one too, and end every sign-in of the person."""
        async with self._bindings.person_lock(person_id):
            outcome, held = await self.held(person_id)
            if held is None:
                return outcome
            named = next((proof for proof in held if proof.id == proof_id), None)
            if named is None:
                return denied("no-such-proof")
            if not await self._recorded("host_remove_proof", person_id, by, proof=proof_id):
                return unavailable("unrecorded")
            await self._proofs.remove(named.holder, proof_id)
            _, left = await self.held(person_id)
            if left is None or any(proof.id == proof_id for proof in left):
                return unavailable("still-held")
            return await end_every_sign_in(self._bindings, self._registry, person_id)

    async def give_code(self, person_id: str, *, by: str) -> tuple[Outcome, str | None]:
        """A new host code for somebody who holds no proof; it ends the one before."""
        async with self._bindings.person_lock(person_id):
            outcome, held = await self.held(person_id)
            if held is None:
                return outcome, None
            if held:
                return denied("holds-a-proof"), None
            if not await self._recorded("host_give_code", person_id, by):
                return unavailable("unrecorded"), None
            ended = await end_every_sign_in(self._bindings, self._registry, person_id)
            if ended.status is not OutcomeStatus.COMPLETE:
                return ended, None
            code = "".join(secrets.choice(_LETTERS) for _ in range(_LENGTH))
            until = (self._clock() + LASTS).isoformat()
            if not await _keep(self._bindings, person_id, f"{until} {_digest(person_id, code)}"):
                return unavailable("unrecorded"), None
        half = _LENGTH // 2
        return complete(), f"{code[:half]}-{code[half:]}"

    async def _recorded(self, kind: str, person_id: str, by: str, **more: str) -> bool:
        written = await self._bindings.record_operation(OperationRecord(
            f"{kind}:{uuid.uuid4().hex}", kind, OperationJournalState.COMPLETE,
            MappingProxyType({}), detail="asked", actor=by,
            snapshot=MappingProxyType({"subject": person_id, "at": "host", **more})))
        return written.status is OutcomeStatus.COMPLETE
