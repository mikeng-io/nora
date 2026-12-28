"""The fake binding store's part that claims an identity's first account."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace

from nora.domain.first_account import (
    CLAIM_FIRST_ACCOUNT,
    FIRST_ACCOUNT_WAIT,
    holds_chat,
    where_id,
)
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationConflictError,
    OperationJournalState,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    complete,
    denied,
)


class FakeFirstAccounts:
    """`FirstAccountStore` over the fake's own dicts."""

    people: dict[str, ManagedPerson]
    accounts: dict[str, ManagedAccount]
    owners: dict[Identifier, str]
    operations: dict[str, OperationRecord]

    def _up(self) -> None: ...

    async def accounts_naming(
        self, identifiers: Collection[Identifier],
    ) -> tuple[ManagedAccount, ...]:
        self._up()
        return tuple(self.accounts[one] for one in sorted(
            {self.owners[i] for i in identifiers if i in self.owners}))

    async def known_otherwise(self, account: ManagedAccount) -> bool:
        self._up()
        kinds = {i.kind for i in account.identifiers}
        return any(one.platform == account.platform and one.account_id != account.account_id
                   and not kinds & {i.kind for i in one.identifiers}
                   for one in self.accounts.values())

    async def arrivals_of(self, person_id: str) -> tuple[OperationRecord, ...]:
        self._up()
        return tuple(r for r in self.operations.values() if {
            "observe_account": r.detail,
            "register_account": r.snapshot.get("person_id"),
            "authentication-session": (r.snapshot.get("binding") or {}).get("person_id"),
        }.get(r.kind) == person_id)

    async def waits(self, *, untold: bool = False) -> tuple[OperationRecord, ...]:
        self._up()
        return tuple(r for r in self.operations.values() if r.kind == FIRST_ACCOUNT_WAIT
                     and r.state is OperationJournalState.PENDING
                     and not (untold and where_id(r.operation_id) in self.operations))

    async def claims(self) -> tuple[OperationRecord, ...]:
        self._up()
        return tuple(r for r in self.operations.values() if r.kind == CLAIM_FIRST_ACCOUNT)

    async def record_operation(self, record: OperationRecord) -> Outcome:
        raise NotImplementedError

    async def claim_account(
        self, *, person_id: str, account: ManagedAccount, record: OperationRecord,
    ) -> Outcome:
        self._up()
        recorded = self.operations.get(record.operation_id)
        if recorded is not None:
            if (recorded.kind, dict(recorded.snapshot)) != (record.kind, dict(record.snapshot)):
                raise OperationConflictError(record.operation_id)
            return complete()
        claimer = self.people.get(person_id)
        if claimer is None or claimer.lifecycle is not PersonLifecycle.ACTIVE:
            return denied("person-changed")
        if holds_chat(a for a in self.accounts.values()
                      if a.person_id == person_id and a.state is AccountState.BOUND):
            return denied("account-held")
        now = self.accounts.get(account.account_id)
        if ({self.owners[i] for i in account.identifiers if i in self.owners}
                - {account.account_id} or (now is not None and (
                    now.revision, now.person_id) != (account.revision, account.person_id))):
            return denied("account-changed")
        self.accounts[account.account_id] = replace(
            account, person_id=person_id, state=AccountState.BOUND,
            identifiers=account.identifiers | (now.identifiers if now else frozenset()),
            revision=1 if now is None else now.revision + 1)
        for identifier in account.identifiers:
            self.owners[identifier] = account.account_id
        return await self.record_operation(record)
