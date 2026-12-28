"""An identity's first account, claimed by writing to Nora: `docs/design/identity/linking.md`."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Protocol

from nora.domain.identity import BoundAccount, Identifier
from nora.domain.managed import ManagedAccount, OperationRecord, Outcome
from nora.domain.registry_rows import CHAT_PLATFORMS

#: The journal kind of a carried-out claim.
CLAIM_FIRST_ACCOUNT = "claim_first_account"
#: The journal kind of a wait for a first account.
FIRST_ACCOUNT_WAIT = "first_account_wait"


def where_id(wait_id: str) -> str:
    """The journal id of what a wait was answered with: where Nora can be written to."""
    return f"{wait_id}:where"


def holds_chat(accounts: Iterable[ManagedAccount | BoundAccount]) -> bool:
    """Whether one of them is a chat account. One that only tells where somebody is leaves the
    first still to be claimed."""
    return any(account.platform in CHAT_PLATFORMS for account in accounts)


@dataclass(frozen=True)
class PrivateChat:
    """The private chat a message came from, as its platform proved it: never what the text says.
    `name` is the sender's own word for themselves."""

    platform: str
    conversation_id: str
    identifiers: frozenset[Identifier]
    name: str | None = None


class FirstAccountStore(Protocol):
    """What claiming a first account reads and writes of the bindings and their journal."""

    async def accounts_naming(
        self, identifiers: Collection[Identifier],
    ) -> tuple[ManagedAccount, ...]:
        """Every account that holds one of these identifiers, bound or not."""
        ...

    async def known_otherwise(self, account: ManagedAccount) -> bool:
        """Whether another account on its platform, bound or not, has no identifier of a kind that
        `account` has. It may be the very same one, known by its other address."""
        ...

    async def arrivals_of(self, person_id: str) -> tuple[OperationRecord, ...]:
        """The journal's records of how this identity was registered and of each sign-in to it."""
        ...

    async def claim_account(
        self, *, person_id: str, account: ManagedAccount, record: OperationRecord,
    ) -> Outcome:
        """Bind `account`, as it was read, to `person_id`, who holds none, and journal `record`:
        all or nothing, and once for one record. It gains the identifiers it lacks. No alias is
        made: who held it keeps their history."""
        ...

    async def waits(self, *, untold: bool = False) -> tuple[OperationRecord, ...]:
        """Every wait that was not ended, oldest first, and no other operation. With `untold`
        only those that nothing is recorded for under `where_id`."""
        ...

    async def claims(self) -> tuple[OperationRecord, ...]:
        """Every claim that was carried out, oldest first."""
        ...
