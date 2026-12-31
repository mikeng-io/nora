"""In-memory `MemoryOperations` and `ClaimActing` fake: claims, records and one lock per store."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from nora.memory import (
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationRecord,
    MemoryOperationWrite,
)

_SHOWN_PARTS = frozenset({"fact", "trait", "guess", "situation"})


@dataclass
class FakeClaim:
    """One claim the fake holds: who it is about, its state, part and the id it replaces.
    `rooms` are the rooms it was drawn from; `None` is a room every viewer may see."""

    identities: tuple[str, ...]
    state: str = "live"
    replaces: str | None = None
    part: str = "fact"
    exposure: str = "external"
    rooms: frozenset[tuple[str, str]] | None = None
    disputed_by: set[str] = field(default_factory=set)
    forgotten: bool = False


@dataclass
class FakeMemoryOperations:
    """Match `SqlMemoryIntake`'s operation path and `SqlSubjectClaims.can_act`; `effects` lists
    each applied (kind, unit, id)."""

    claims: dict[tuple[str, str], FakeClaim] = field(default_factory=dict)
    records: dict[tuple[str, UUID], MemoryOperationRecord] = field(default_factory=dict)
    effects: list[tuple[str, str, str]] = field(default_factory=list)
    lose_commit: bool = False
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def _family(self, unit: str, claim_id: str) -> list[FakeClaim]:
        family, frontier = {claim_id}, [claim_id]
        while frontier:
            current = frontier.pop()
            claim = self.claims.get((unit, current))
            linked = {key[1] for key, held in self.claims.items()
                      if key[0] == unit and held.replaces == current}
            if claim is not None and claim.replaces is not None:
                linked.add(claim.replaces)
            frontier.extend(linked - family)
            family |= linked
        return [self.claims[(unit, member)] for member in family if (unit, member) in self.claims]

    def _actionable(self, kind: str, actor: str, unit: str, claim_id: str) -> bool:
        """The state part of `can_act`, as `actionable_claims` states it."""
        claim = self.claims.get((unit, claim_id))
        if claim is None or actor not in claim.identities or claim.exposure != "external":
            return False
        if claim.part not in _SHOWN_PARTS:
            return False
        if any(member.forgotten for member in self._family(unit, claim_id)):
            return False
        if claim.state in {"live", "awaiting_weighing", "retired"}:
            return not any(member.state == "hidden" for member in self._family(unit, claim_id))
        return kind == "forget" and claim.state == "hidden" and actor in claim.disputed_by

    def _store(self, op: MemoryOperationIn) -> MemoryOperationWrite:
        held = self.records.get((op.actor, op.id))
        if held is not None:
            if held.digest == op.digest:
                return MemoryOperationWrite("repeat", held)
            return MemoryOperationWrite("conflict")
        record = MemoryOperationRecord(
            actor=op.actor, id=op.id, kind=op.kind, unit=op.unit, subject=op.subject,
            digest=op.digest, outcome=op.outcome, reason=op.reason,
            recorded_at=datetime.now(UTC), revision=op.revision,
        )
        self.records[(op.actor, op.id)] = record
        return MemoryOperationWrite("written", record)

    async def can_act(
        self, *, kind: str, actor: str, unit: str, claim_id: str,
        viewer_rooms: Collection[tuple[str, str]], outside: bool = False,
    ) -> bool:
        claim = self.claims.get((unit, claim_id))
        if claim is not None and claim.rooms is not None and not claim.rooms <= set(viewer_rooms):
            return False
        return self._actionable(kind, actor, unit, claim_id)

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        return self.records.get((actor, operation_id))

    async def record_rejection(self, record: MemoryOperationIn) -> MemoryOperationWrite:
        async with self._lock:
            return self._store(record)

    async def apply(self, record: MemoryOperationIn, *, at: datetime) -> MemoryOperationWrite:
        async with self._lock:
            if (record.actor, record.id) in self.records:
                return self._store(record)
            if not self._actionable(record.kind, record.actor, record.unit, record.subject):
                return MemoryOperationWrite("gone")
            claim = self.claims[(record.unit, record.subject)]
            if record.kind == "forget":
                claim.state, claim.forgotten = "hidden", True
            else:
                claim.state = "hidden"
                claim.disputed_by.add(record.actor)
            self.effects.append((record.kind, record.unit, record.subject))
            written = self._store(record)
            if self.lose_commit:
                raise MemoryCommitUncertainError("fake commit answer lost")
            return written
