"""In-memory `StatementRecord` test double bound to the same contract as `SqlStatementRecord`."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from nora.domain.access_contract import (
    ANYONE,
    ANYONE_ACTIONS,
    INSTANCE_ACTIONS,
    Action,
    Effect,
    ResourceAddress,
    ResourceKind,
    Statement,
    Subject,
    statement_row,
)
from nora.domain.changes import Change, management_notice
from nora.domain.managed import Outcome, complete, denied


def _check_statement(statement: Statement) -> bool:
    """Mirror `access_statement`'s database CHECK constraints."""
    if statement.resource.kind is ResourceKind.DIRECT_ROOM:
        return False
    if statement.subject is ANYONE and (
        statement.effect is not Effect.ALLOW or statement.action not in ANYONE_ACTIONS
    ):
        return False
    if (statement.action in INSTANCE_ACTIONS
            and statement.resource.kind is not ResourceKind.INSTANCE):
        return False
    if statement.action is Action.DIRECT:
        if statement.effect is Effect.ALLOW and statement.resource.kind is not ResourceKind.UNIT:
            return False
        if statement.effect is Effect.DENY and statement.resource.kind not in (
            ResourceKind.UNIT,
            ResourceKind.INSTANCE,
        ):
            return False
    return True


def _told(resource: ResourceAddress, actions: Iterable[Action]) -> Change:
    return management_notice(
        "changes", "people", "statements", "subjects", resource=resource, actions=actions)


class FakeStatementRecord:
    """Contract-bound in-memory `StatementRecord` with switchable outages."""

    def __init__(self) -> None:
        self.statements: set[Statement] = set()
        self.blocks: dict[Subject, str] = {}
        self.down: bool = False
        #: Each change with its operation and a time of its own, a second after the one before: the
        #: database's history.
        self.log: list[tuple[datetime, frozenset[Statement], frozenset[Statement], str]] = []
        #: Every notice sent, in order, as the change stream would hear it.
        self.told: list[Change] = []

    def _up(self) -> None:
        if self.down:
            raise RuntimeError("fake statement record is down")

    async def all_statements(self) -> tuple[Statement, ...]:
        self._up()
        return tuple(sorted(self.statements, key=statement_row))

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        narrow: Iterable[Subject] = (),
        operation_id: str,
    ) -> Outcome:
        self._up()
        to_add = tuple(add)
        for statement in to_add:
            if not _check_statement(statement):
                return denied("invalid-statement")
        released, before = frozenset(release), set(self.statements)
        at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC) + timedelta(seconds=len(self.log))
        self.log.append((at, released, frozenset(to_add), operation_id))
        self.statements.difference_update(released)
        self.statements.update(to_add)
        changed: dict[ResourceAddress, set[Action]] = {}
        for statement in before ^ self.statements:
            changed.setdefault(statement.resource, set()).add(statement.action)
        self.told += [_told(place, actions) for place, actions in changed.items()]
        for subject in {statement.subject for statement in before ^ self.statements}.intersection(
                narrow):
            self.blocks.setdefault(subject, operation_id)
        return complete()

    async def tell_in_force(self, resource: ResourceAddress, actions: Iterable[Action]) -> None:
        self._up()
        self.told.append(_told(resource, actions))

    async def blocked_subjects(self) -> frozenset[Subject]:
        self._up()
        return frozenset(self.blocks)

    async def clear_blocks(self) -> Outcome:
        self._up()
        self.blocks.clear()
        return complete()
