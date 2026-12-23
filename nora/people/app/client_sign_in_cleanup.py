"""Clearing ended client sign-ins from the issuer: nobody waits for it, because the door already
refuses them (docs/design/api/callers.md, «Client sign-in»)."""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import replace
from types import MappingProxyType

from nora.domain.managed import OperationJournalState, OperationRecord, OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.domain.sessions import CLEAR_CLIENT_SIGN_INS, Issuer

log = logging.getLogger("nora.people.client_sign_in_cleanup")


class ClientSignInCleanup:
    """Ends at the issuer what Nora ended, until it is done. It ends only approvals older than
    the last ending, so one given since is never touched."""

    def __init__(self, bindings: BindingStore, issuer: Issuer) -> None:
        self._bindings = bindings
        self._issuer = issuer
        self._misses: Counter[str] = Counter()

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Carry out what the journal still owes, up to the first call the issuer does not answer:
        the rest stays owed for the next pass, which starts with what failed least often, so one
        person's unreadable list holds up nobody else's."""
        finished: list[OperationRecord] = []
        owed = [record for record in await self._bindings.incomplete_operations()
                if record.kind == CLEAR_CLIENT_SIGN_INS]
        for record in sorted(owed, key=lambda record: self._misses[record.operation_id]):
            if not await self._cleared(record.snapshot["person"]):
                self._misses[record.operation_id] += 1
                break
            self._misses.pop(record.operation_id, None)
            done = replace(record, state=OperationJournalState.COMPLETE, outcome="complete",
                           steps=MappingProxyType({"hydra": "done"}))
            if (await self._bindings.update_operation(done)).status is OutcomeStatus.COMPLETE:
                finished.append(done)
        if len(finished) < len(owed):
            log.warning("%s endings of client sign-ins are not yet cleared from the issuer",
                        len(owed) - len(finished))
        return tuple(finished)

    async def _cleared(self, person_id: str) -> bool:
        read, held = await self._issuer.client_sign_ins(subject=person_id)
        if read.status is not OutcomeStatus.COMPLETE or held is None:
            return False
        ended = await self._bindings.client_sign_ins_ended(person_id)
        for item in held:
            if item.approval.ended == ended:
                continue
            outcome = await self._issuer.end_client_sign_in(sign_in_id=item.approval.sign_in_id)
            if outcome.status is not OutcomeStatus.COMPLETE:
                return False
        return True
