"""The port that reads the statements standing on one resource, with whom each now names."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from nora.domain.access_contract import ResourceAddress, Statement, Subject


@dataclass(frozen=True)
class HeldStatement:
    """One stored row of a statement: its source, when it was recorded, and its subject as
    the identity it now is, a merged identity folded into the one it became."""

    statement: Statement
    holder: Subject
    #: The holder's display name; empty for *anyone* or an identity with no record.
    name: str
    since: datetime


@runtime_checkable
class StatementReads(Protocol):
    """Reads Nora's statement record one resource at a time; a failure raises."""

    async def statements_on(self, resource: ResourceAddress) -> tuple[HeldStatement, ...]:
        """Every row standing on `resource` itself, never on its ancestors or children."""
        ...
