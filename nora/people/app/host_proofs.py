"""A person's strong proofs as whoever runs Nora looks after them at the host
(docs/design/web/sign-in.md, «At the host»): see them, remove one, and give the person a host
code, which counts once as a fresh strong proof so that they can set up their next one."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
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
from nora.people.app.proof_records import held_by, holds_management
from nora.people.domain.proofs import ProofAuthority
from nora.people.domain.statement_record import StatementRecord

#: How long a host code may wait to be typed.
LASTS = timedelta(minutes=10)
#: Read out over a phone: no letter that sounds or looks like a digit.
_LETTERS, _LENGTH = "ABCDEFGHJKMNPQRSTUVWXYZ23456789", 10
_KIND, _USED = "host-code", "used"


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _record_id(person_id: str) -> str:
    return "host-code:" + hashlib.sha256(person_id.encode()).hexdigest()


def _digest(person_id: str, code: str) -> str:
    typed = "".join(letter for letter in code.upper() if letter.isalnum())
    return hashlib.sha256(f"{person_id}\x1f{typed}".encode()).hexdigest()


async def _keep(bindings: BindingStore, person_id: str, detail: str) -> bool:
    record = OperationRecord(_record_id(person_id), _KIND, OperationJournalState.COMPLETE,
                             MappingProxyType({}), detail=detail)
    await bindings.record_operation(record)
    return (await bindings.update_operation(record)).status is OutcomeStatus.COMPLETE


async def waiting_code(bindings: BindingStore, person_id: str, *, now: datetime) -> str | None:
    """The digest of the host code that waits for this person, or None."""
    record = await bindings.operation(_record_id(person_id))
    if record is None or record.kind != _KIND or record.detail == _USED:
        return None
    until, _, digest = record.detail.partition(" ")
    return digest if now < datetime.fromisoformat(until) else None


async def use_host_code(
    bindings: BindingStore, person_id: str, code: str, *, waiting: str,
) -> bool:
    """Whether `code` is the `waiting` one, which is recorded and used up by that. The caller
    holds the person's lock and counts the tries."""
    if not hmac.compare_digest(waiting, _digest(person_id, code)):
        return False
    written = await bindings.record_operation(_act(
        "host_code_used", person_id, by=person_id, detail="complete"))
    if written.status is not OutcomeStatus.COMPLETE or not await _keep(
            bindings, person_id, _USED):
        raise RuntimeError("a host code could not be used up")
    return True


def _act(kind: str, person_id: str, *, by: str, detail: str, **more: str) -> OperationRecord:
    return OperationRecord(
        f"{kind}:{uuid.uuid4().hex}", kind, OperationJournalState.COMPLETE, MappingProxyType({}),
        detail=detail, actor=by,
        snapshot=MappingProxyType({"subject": person_id, "at": "host", **more}))


class HostProofs:
    """What the operator does at the host, each for one person and recorded with who did it and
    how it ended. An act that ends halfway is finished by the same act again."""

    def __init__(
        self, *, bindings: BindingStore, statements: StatementRecord, proofs: ProofAuthority,
        registry: IdentityRegistry, clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._bindings, self._statements = bindings, statements
        self._proofs, self._registry = proofs, registry
        self._clock = clock

    async def held(self, person_id: str) -> tuple[Outcome, tuple[HeldProof, ...] | None]:
        return await held_by(self._bindings, self._proofs, person_id)

    async def remove(self, person_id: str, proof_id: str, *, by: str) -> Outcome:
        """Remove one, the last one too, and end every sign-in of the person and the host code
        that waits for them. The sign-ins end even when the proof is gone already, so that a
        removal which could not end them is finished by asking again."""
        async with self._bindings.person_lock(person_id):
            async def _do() -> Outcome:
                outcome, held = await self.held(person_id)
                if held is None:
                    return outcome
                named = next((proof for proof in held if proof.id == proof_id), None)
                if named is not None:
                    await self._proofs.remove(named.holder, proof_id)
                    _, held = await self.held(person_id)
                ended = await self._signed_out(person_id)
                if held is None or any(proof.id == proof_id for proof in held):
                    return unavailable("still-held")
                if ended.status is not OutcomeStatus.COMPLETE:
                    return ended
                return complete() if named is not None else denied("no-such-proof")

            return await self._recorded("host_remove_proof", person_id, by, _do, proof=proof_id)

    async def give_code(self, person_id: str, *, by: str) -> tuple[Outcome, str | None]:
        """A new host code for somebody who may manage and holds no proof; it ends the one
        before."""
        made: list[str] = []

        async def _do() -> Outcome:
            outcome, held = await self.held(person_id)
            if held is None:
                return outcome
            if held:
                return denied("holds-a-proof")
            manages = await holds_management(self._bindings, self._statements, person_id)
            if not manages:
                return unavailable("management-unread") if manages is None else denied(
                    "manages-nothing")
            ended = await self._signed_out(person_id)
            if ended.status is not OutcomeStatus.COMPLETE:
                return ended
            code = "".join(secrets.choice(_LETTERS) for _ in range(_LENGTH))
            until = (self._clock() + LASTS).isoformat()
            if not await _keep(self._bindings, person_id, f"{until} {_digest(person_id, code)}"):
                return unavailable("unrecorded")
            made.append(f"{code[:_LENGTH // 2]}-{code[_LENGTH // 2:]}")
            return complete()

        async with self._bindings.person_lock(person_id):
            outcome = await self._recorded("host_give_code", person_id, by, _do)
        return outcome, made[0] if made else None

    async def _signed_out(self, person_id: str) -> Outcome:
        ended = await end_every_sign_in(self._bindings, self._registry, person_id)
        return ended if await _keep(self._bindings, person_id, _USED) else unavailable(
            "unrecorded")

    async def _recorded(
        self, kind: str, person_id: str, by: str, act: Callable[[], Awaitable[Outcome]],
        **more: str,
    ) -> Outcome:
        """Run `act`, on record before it begins and with how it ended after."""
        record = _act(kind, person_id, by=by, detail="asked", **more)
        if (await self._bindings.record_operation(record)).status is not OutcomeStatus.COMPLETE:
            return unavailable("unrecorded")
        outcome = await act()
        await self._bindings.update_operation(
            replace(record, outcome=outcome.status.value, detail=outcome.detail or "done"))
        return outcome
