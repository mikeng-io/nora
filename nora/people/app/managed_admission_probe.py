"""Inspect even rows hidden by port reads to prove an empty or owned target. Publish each person
with its hold and complete the journal with release in separate atomic transactions so neither
boundary is half-visible."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from nora.domain.managed import (
    ManagedAccount,
    ManagedPerson,
    OperationRecord,
    Outcome,
)


@dataclass(frozen=True)
class AdmissionFacts:
    """Every managed row the target holds, projected for the emptiness/resume
    proof — including rows the port reads hide (suspended people, revoked
    accounts, holds, foreign journals, link state)."""
    persons: frozenset[tuple[str, str, bool]]      # (id, lifecycle, kratos-correlated)
    accounts: frozenset[tuple[str, str, str]]      # (account_id, person_id, state)
    identifiers: frozenset[tuple[str, str, str]]   # (platform, kind, value)
    aliases: frozenset[tuple[str, str]]            # (former_id, person_id)
    memberships: frozenset[tuple[str, str, str, str]]  # (person, kind, scope_id, state)
    supports: frozenset[tuple[str, str, str, str]]     # (person, kind, scope_id, source)
    operations: frozenset[tuple[str, str, str]]        # (operation_id, kind, state)
    holds: frozenset[tuple[str, str]]                  # (person_id, operation_id)
    blocks: int
    link_rows: int
    scoped_names: int   # an import writes none — any row is foreign state
    statements: frozenset[tuple[str | None, str, str, str, str, str]] = frozenset()


class AdmissionProbe(Protocol):
    """Prove target ownership beyond port visibility. Commit people with holds and completion with
    release of only this import's holds."""

    async def facts(self) -> AdmissionFacts:
        """The target's full managed row projection."""

    async def publish_held_person(
        self, *, person: ManagedPerson, accounts: tuple[ManagedAccount, ...],
        operation_id: str, social: bool,
    ) -> Outcome:
        """Commit the person, their social choice, possibly empty accounts and hold together so no
        partial or unprotected person becomes visible."""

    async def complete_import(
        self, record: OperationRecord, *, person_ids: tuple[str, ...]
    ) -> Outcome:
        """Commit completion with release of exactly this import's holds. Refuse a rejected journal
        update. A lost commit reply stays uncertain until retry reads the outcome."""
