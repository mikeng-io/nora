"""The set-up link: how the first person comes in to a Nora whom nobody looks after
(docs/design/system/connections.md «Set-up from nothing»), and the port of what is kept of it."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Protocol

from nora.domain.access_contract import Statement
from nora.domain.managed import OperationRecord

#: How long a printed link opens anything.
LASTS = timedelta(hours=1)
#: How often one link is tried: a passkey begun with it, or its first letters with a wrong rest.
TRIES = 10
#: The letters that say which link is meant. They are no secret, so that whoever only guesses
#: names no link and uses none of its tries up.
HANDLE = 8


@dataclass(frozen=True)
class FirstPerson:
    """Who began with the link: an identity Kratos has and Nora does not, until it is used."""

    person_id: str
    kratos_identity_id: str
    name: str


class Ended(Enum):
    """How using the link up ended. Only `YOURS` changed anything."""

    YOURS = "yours"
    ANOTHER_WAS_FIRST = "another_was_first"
    CLOSED = "closed"


class SetUpLinks(Protocol):
    """The one link and what was begun with it. Every method raises where the record cannot be
    read or written; what `look_after` then did is for the caller to find out."""

    async def make(self, secret: str) -> datetime | None:
        """Keep this link's digest in place of the one before, until when; None, and nothing
        kept, once somebody looks or ever looked after her."""
        ...

    async def opens(self, secret: str) -> bool:
        """Whether the link still opens something. A wrong one that names it takes a try."""
        ...

    async def begin(self, secret: str, ceremony: str, first: FirstPerson) -> bool:
        """Note who a ceremony was opened for, which takes a try. False when the link is over."""
        ...

    async def begun(self, secret: str, ceremony: str) -> FirstPerson | Ended:
        """Who this link opened the ceremony for, while `look_after` would still take them; else
        how it would end. It holds nobody off, so `look_after` asks again."""
        ...

    async def look_after(
        self, secret: str, ceremony: str, *, statements: Iterable[Statement],
        operation: OperationRecord,
    ) -> Ended:
        """In one transaction register whom the ceremony was opened for, hold `statements`,
        journal `operation` and use the link up; or change nothing."""
        ...
