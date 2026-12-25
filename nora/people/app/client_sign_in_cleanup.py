"""Clearing from the issuer what Nora ended: client sign-ins, which the door refuses already, and
what apps were told, which ends nowhere else (docs/design/api/callers.md)."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from nora.domain.managed import OperationJournalState, OperationRecord, OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.domain.sessions import CLEAR_CLIENT_SIGN_INS, LEFT, Issuer

log = logging.getLogger("nora.people.client_sign_in_cleanup")

# How long a browser may hold back a yes that an app was given before the ending. The issuer has no
# record of it until then: Hydra's default `ttl.login_consent_request`, and a minute for two clocks.
YES_HELD_BACK = timedelta(minutes=31)
_DONE, _AGAIN = "done", "again"


class ClientSignInCleanup:
    """Ends at the issuer what Nora ended, until it is done. It ends only approvals older than
    the last ending, so one given since is never touched. What `apps` were told of a person it
    ends at once, and again when no yes from before can come back any more; after a membership's
    end only for whoever is not `in_a_unit`."""

    def __init__(
        self, bindings: BindingStore, issuer: Issuer, *, apps: Sequence[str] = (),
        in_a_unit: Callable[[str], Awaitable[bool]] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if apps and in_a_unit is None:
            raise ValueError("apps need to know who is in a unit")
        self._bindings = bindings
        self._issuer = issuer
        self._apps, self._in_a_unit = tuple(apps), in_a_unit
        self._now = now
        self._misses: Counter[tuple[str, str]] = Counter()

    async def reconcile(self) -> tuple[OperationRecord, ...]:
        """Carry out what the journal still owes: everybody's apps first, which nothing else ends,
        then their client sign-ins. Each goes up to the first call the issuer does not answer: the
        rest stays owed for the next pass, which starts with what failed least often, so one
        person's unreadable list holds up nobody else's."""
        owed = {record.operation_id: record
                for record in await self._bindings.incomplete_operations()
                if record.kind == CLEAR_CLIENT_SIGN_INS}
        for name, carry_out in (("apps", self._end_apps), ("hydra", self._end_sign_ins)):
            for record in sorted(owed.values(), key=lambda r: self._misses[name, r.operation_id]):
                try:
                    step = await carry_out(record)
                except Exception as error:  # noqa: BLE001 — who is in a unit cannot be read now
                    log.warning("an ending waits: %s", type(error).__name__)
                    self._misses[name, record.operation_id] += 1
                    continue
                if step is None:
                    self._misses[name, record.operation_id] += 1
                    break
                self._misses.pop((name, record.operation_id), None)
                if step != record.steps.get(name):
                    owed[record.operation_id] = await self._stepped(record, name, step)
        undone = sum(not {_DONE, _AGAIN} >= {record.steps.get("apps"), record.steps.get("hydra")}
                     for record in owed.values())
        if undone:
            log.warning("%s endings of client sign-ins are not yet cleared from the issuer", undone)
        return tuple(record for record in owed.values()
                     if record.state is OperationJournalState.COMPLETE)

    async def _stepped(self, record: OperationRecord, name: str, step: str) -> OperationRecord:
        after = replace(record, steps=MappingProxyType({**record.steps, name: step}))
        if after.steps.get("apps") == after.steps.get("hydra") == _DONE:
            after = replace(after, state=OperationJournalState.COMPLETE, outcome="complete")
        kept = (await self._bindings.update_operation(after)).status is OutcomeStatus.COMPLETE
        return after if kept else record

    async def _end_apps(self, record: OperationRecord) -> str | None:
        """What the step is now, or None where the issuer did not answer."""
        step, person_id = record.steps.get("apps"), record.snapshot["person"]
        last = (record.recorded_at is not None
                and self._now() - record.recorded_at >= YES_HELD_BACK)
        if step == _DONE or (step == _AGAIN and not last):
            return step
        if not self._apps or self._in_a_unit is None or (
                record.snapshot.get(LEFT) and await self._in_a_unit(person_id)):
            return _DONE
        for app in self._apps:
            ended = await self._issuer.end_app(subject=person_id, client_id=app)
            if ended.status is not OutcomeStatus.COMPLETE:
                return None
        return _DONE if last else _AGAIN

    async def _end_sign_ins(self, record: OperationRecord) -> str | None:
        if record.steps.get("hydra") == _DONE or record.snapshot.get(LEFT):
            return _DONE
        return _DONE if await self._cleared(record.snapshot["person"]) else None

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
