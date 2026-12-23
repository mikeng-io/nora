"""Clearing ended client sign-ins from the issuer: nobody waits for it, because the door already
refuses them (docs/design/api/callers.md, «Client sign-in»)."""

from __future__ import annotations

import logging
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

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Carry out what the journal still owes; what fails stays owed for the next pass."""
        finished: list[OperationRecord] = []
        owed = [record for record in await self._bindings.incomplete_operations()
                if record.kind == CLEAR_CLIENT_SIGN_INS]
        for record in owed:
            if not await self._cleared(record.snapshot["person"]):
                continue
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
        outcomes = [await self._issuer.end_client_sign_in(sign_in_id=item.approval.sign_in_id)
                    for item in held if item.approval.ended != ended]
        return all(outcome.status is OutcomeStatus.COMPLETE for outcome in outcomes)
