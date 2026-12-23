"""Link codes: made for one account, brought once from another, and gone within minutes.

A code is a record of people's operation journal under its hash; the code itself is in no record
and is worked out again for the operation that asked for it. One lock takes every spend in turn,
across processes, so it is used once.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import MappingProxyType

from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedError,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
)
from nora.domain.managed_ports import BindingStore
from nora.people.domain.links import code_digest, code_for

_KIND = "link_code_issued"
_ISSUED, _USED = "issued", "used"


@dataclass(frozen=True)
class LiveCode:
    """A code that could be brought when it was read, and the account it was made for."""

    record: OperationRecord
    account: ManagedAccount


class LinkCodes:
    """Makes, finds and spends link codes."""

    def __init__(
        self, bindings: BindingStore, *, key: bytes, lifetime: timedelta,
        clock: Callable[[], datetime],
    ) -> None:
        self._bindings = bindings
        self._key = key
        self._lifetime = lifetime
        self._clock = clock

    async def make(self, account: ManagedAccount, *, asked_by: str) -> tuple[str, datetime]:
        """A code for `account`, asked for by one operation, and when it lapses; raises when it
        cannot be recorded."""
        code, until = code_for(self._key, asked_by), self._clock() + self._lifetime
        written = await self._bindings.record_operation(OperationRecord(
            self._record_id(code), _KIND, OperationJournalState.COMPLETE, MappingProxyType({}),
            outcome=_ISSUED, snapshot=MappingProxyType({
                "account_id": account.account_id, "person_id": account.person_id,
                "account_revision": account.revision, "until": until.isoformat()})))
        if written.status is not OutcomeStatus.COMPLETE:
            raise ManagedError("the link code was not recorded")
        return code, until

    async def made(self, *, asked_by: str) -> tuple[str, datetime] | None:
        """The code that operation made and when it lapses, or None once it cannot be brought."""
        code = code_for(self._key, asked_by)
        live = await self.find(code)
        return None if live is None else (
            code, datetime.fromisoformat(live.record.snapshot["until"]))

    async def find(self, code: str) -> LiveCode | None:
        """The live code, or None alike for one never made, used, lapsed, or whose account
        changed hands since."""
        record = await self._bindings.operation(self._record_id(code))
        if record is None or record.kind != _KIND or record.outcome != _ISSUED:
            return None
        made = record.snapshot
        if datetime.fromisoformat(made["until"]) <= self._clock():
            return None
        account = await self._bindings.account_record(made["account_id"])
        if (account is None or account.state is not AccountState.BOUND
                or account.person_id != made["person_id"]
                or account.revision != made["account_revision"]):
            return None
        return LiveCode(record, account)

    async def spend(self, code: str) -> LiveCode | None:
        """Use the code up; None when somebody else did, or it is no longer live."""
        async with self._bindings.mutation():
            live = await self.find(code)
            if live is None:
                return None
            written = await self._bindings.update_operation(replace(live.record, outcome=_USED))
            return live if written.status is OutcomeStatus.COMPLETE else None

    @staticmethod
    def _record_id(code: str) -> str:
        return f"link-code:{code_digest(code)}"
