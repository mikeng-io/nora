"""In-memory `StatementRecord` test double bound to the same contract as `SqlStatementRecord`."""

from __future__ import annotations

from collections.abc import Iterable

from nora.domain.access_contract import (
    ANYONE,
    ANYONE_ACTIONS,
    Action,
    Effect,
    Identity,
    ResourceKind,
    SourceKind,
    Statement,
    Subject,
)
from nora.domain.managed import ManagedError, Outcome, complete, denied


def _statement_key(statement: Statement) -> tuple[str, str, str, str, str, str]:
    subject = "" if statement.subject is ANYONE else f"1:{statement.subject.id}"
    src = (
        "authored"
        if statement.source.kind is SourceKind.AUTHORED
        else (statement.source.roster or "")
    )
    return (
        subject,
        statement.resource.kind.value,
        statement.resource.key,
        statement.action.value,
        statement.effect.value,
        src,
    )


def _check_statement(statement: Statement) -> bool:
    """Mirror `access_statement`'s database CHECK constraints."""
    if statement.source.kind is SourceKind.DERIVED and statement.source.roster == "authored":
        raise ManagedError("derived source roster cannot be 'authored'")
    if statement.resource.kind is ResourceKind.DIRECT_ROOM:
        return False
    if statement.subject is ANYONE and (
        statement.effect is not Effect.ALLOW or statement.action not in ANYONE_ACTIONS
    ):
        return False
    if statement.action is Action.DIRECT:
        if statement.effect is Effect.ALLOW and statement.resource.kind is not ResourceKind.UNIT:
            return False
        if statement.effect is Effect.DENY and statement.resource.kind not in (
            ResourceKind.UNIT,
            ResourceKind.WORKSPACE,
        ):
            return False
    return True


class FakeStatementRecord:
    """Contract-bound in-memory `StatementRecord` with switchable outages."""

    def __init__(self) -> None:
        self.statements: set[Statement] = set()
        self.blocks: dict[Subject, str] = {}
        self.down: bool = False

    def _up(self) -> None:
        if self.down:
            raise RuntimeError("fake statement record is down")

    async def all_statements(self) -> tuple[Statement, ...]:
        self._up()
        return tuple(sorted(self.statements, key=_statement_key))

    async def change(
        self,
        *,
        add: Iterable[Statement] = (),
        release: Iterable[Statement] = (),
        narrow: Iterable[Subject] = (),
        operation_id: str,
    ) -> Outcome:
        self._up()
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ManagedError("a statement change requires an operation_id")
        to_release = tuple(release)
        to_add = tuple(add)
        to_narrow = tuple(dict.fromkeys(narrow))
        for statement in to_release:
            if (
                statement.source.kind is SourceKind.DERIVED
                and statement.source.roster == "authored"
            ):
                raise ManagedError("derived source roster cannot be 'authored'")
        for statement in to_add:
            if not _check_statement(statement):
                return denied("invalid-statement")
        for statement in to_release:
            self.statements.discard(statement)
        for statement in to_add:
            self.statements.add(statement)
        for subject in to_narrow:
            self.blocks.setdefault(subject, operation_id)
        return complete()

    async def consolidate(self, *, survivor: str, former: str) -> Outcome:
        self._up()
        if not survivor.strip() or not former.strip():
            raise ManagedError("consolidate requires non-blank survivor and former ids")
        if survivor == former:
            return complete()
        old = Identity(former)
        new = Identity(survivor)
        moved = {
            Statement(
                subject=new if s.subject == old else s.subject,
                action=s.action,
                resource=s.resource,
                effect=s.effect,
                source=s.source,
            )
            for s in self.statements
        }
        self.statements = moved
        if old in self.blocks:
            op_id = self.blocks.pop(old)
            self.blocks.setdefault(new, op_id)
        return complete()

    async def blocked_subjects(self) -> frozenset[Subject]:
        self._up()
        return frozenset(self.blocks)

    async def clear_blocks(self) -> Outcome:
        self._up()
        self.blocks.clear()
        return complete()
