"""Ory Keto adapter for `GrantStore`: evaluates the access contract over batch checks and
rebuilds containment and statements in force via atomic `PATCH /admin/relation-tuples`."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence

from nora.domain.access_contract import (
    ANYONE,
    ANYONE_ACTIONS,
    PARENT_KINDS,
    Effect,
    Question,
    ResourceKind,
    ResourceRegistry,
    Statement,
    Subject,
    refusal,
    resolve_question,
)
from nora.domain.managed import (
    CheckResult,
    Outcome,
    OutcomeStatus,
    Verdict,
    allowed,
    check_denied,
    check_unavailable,
    complete,
    denied,
    incomplete,
    unavailable,
)
from nora.infra.ory import KetoClient, RelationTuple
from nora.people.domain.grant_store import GrantStore

#: Reserved Keto subject id for *anyone*. Every `Identity` is encoded with `_IDENTITY_PREFIX`,
#: so no identity id can ever collide with this subject.
ANYONE_SUBJECT_ID = "anyone"
_IDENTITY_PREFIX = "identity:"

#: How often one answer is asked before writes that keep overtaking it make it unavailable,
#: and the pause between tries that lets a short write land.
_ASK_TRIES = 3
_ASK_RETRY_PAUSE_SECONDS = 0.02

_RESOURCE_NAMESPACE: dict[ResourceKind, str] = {
    ResourceKind.WORKSPACE: "Workspace",
    ResourceKind.UNIT: "Unit",
    ResourceKind.SPACE: "Space",
    ResourceKind.GROUP_ROOM: "Room",
}


def _subject_id(subject: Subject) -> str:
    if subject is ANYONE:
        return ANYONE_SUBJECT_ID
    return f"{_IDENTITY_PREFIX}{subject.id}"


def _tuple_sort_key(row: RelationTuple) -> tuple[str, str, str, str, str, str, str]:
    sub_ns, sub_obj = row.subject_set if row.subject_set is not None else ("", "")
    return (
        row.namespace,
        row.object,
        row.relation,
        row.subject_id or "",
        sub_ns,
        sub_obj,
        row.subject_set_relation,
    )


def _desired_tuples(
    registry: ResourceRegistry, statements: Sequence[Statement]
) -> frozenset[RelationTuple]:
    desired: set[RelationTuple] = set()
    for resource in registry.registered():
        if resource.address.kind is ResourceKind.DIRECT_ROOM or resource.parent is None:
            continue
        if resource.parent.kind not in PARENT_KINDS[resource.address.kind]:
            continue
        if registry.lookup(resource.parent) is None:
            continue
        desired.add(
            RelationTuple(
                namespace=_RESOURCE_NAMESPACE[resource.address.kind],
                object=resource.address.key,
                relation=resource.parent.kind.value,
                subject_set=(_RESOURCE_NAMESPACE[resource.parent.kind], resource.parent.key),
            )
        )
    for statement in statements:
        held = registry.lookup(statement.resource)
        if held is None or held.retired:
            continue
        prefix = "grant" if statement.effect is Effect.ALLOW else "deny"
        desired.add(
            RelationTuple(
                namespace=_RESOURCE_NAMESPACE[statement.resource.kind],
                object=statement.resource.key,
                relation=f"{prefix}_{statement.action.value}",
                subject_id=_subject_id(statement.subject),
            )
        )
    return frozenset(desired)


def _combine_anyone(
    own: CheckResult, everyone: CheckResult, blocked: CheckResult
) -> CheckResult:
    for part in (own, everyone, blocked):
        if part.verdict is Verdict.UNAVAILABLE:
            return part
    if own.allowed or (everyone.allowed and not blocked.allowed):
        return allowed()
    return check_denied()


class KetoGrantStore(GrantStore):
    """`GrantStore` backed by Ory Keto v26.2.0 (`POST /relation-tuples/batch/check` and
    `PATCH /admin/relation-tuples`)."""

    def __init__(self, client: KetoClient) -> None:
        self._client = client
        self._writing = asyncio.Lock()
        #: Odd while a write is in flight; moves on twice per write.
        self._writes = 0

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        # A verdict takes several checks, so an answer is kept only if no write was in flight or
        # began meanwhile; a reader takes no lock, and writes that keep overtaking it fail closed.
        # ponytail: sees this process's writes only; share a revision if a second process writes.
        if not questions:
            return ()
        for attempt in range(_ASK_TRIES):
            if attempt:
                await asyncio.sleep(_ASK_RETRY_PAUSE_SECONDS)
            before = self._writes
            if before % 2:
                continue
            answers = await self._ask(questions, registry)
            if self._writes == before:
                return answers
        return tuple(check_unavailable("grants-changing") for _ in questions)

    async def _ask(
        self, questions: Sequence[Question], registry: ResourceRegistry
    ) -> tuple[CheckResult, ...]:
        tuple_index: dict[RelationTuple, int] = {}
        pending: list[RelationTuple] = []

        def _slot(row: RelationTuple) -> int:
            idx = tuple_index.get(row)
            if idx is None:
                idx = len(pending)
                tuple_index[row] = idx
                pending.append(row)
            return idx

        plan: list[tuple[int] | tuple[int, int, int] | None] = []
        for question in questions:
            effective = resolve_question(question, registry)
            if effective is None:
                plan.append(None)
                continue
            namespace = _RESOURCE_NAMESPACE[effective.resource.kind]
            obj = effective.resource.key
            permit = effective.action.value
            if effective.sender is None:
                plan.append(
                    (_slot(RelationTuple(namespace, obj, permit, subject_id=ANYONE_SUBJECT_ID)),)
                )
            elif effective.action in ANYONE_ACTIONS:
                sid = _subject_id(effective.sender)
                plan.append(
                    (
                        _slot(RelationTuple(namespace, obj, permit, subject_id=sid)),
                        _slot(RelationTuple(namespace, obj, permit, subject_id=ANYONE_SUBJECT_ID)),
                        _slot(RelationTuple(namespace, obj, f"blocked_{permit}", subject_id=sid)),
                    )
                )
            else:
                sid = _subject_id(effective.sender)
                plan.append((_slot(RelationTuple(namespace, obj, permit, subject_id=sid)),))

        checked = await self._client.batch_check(pending) if pending else ()
        if len(checked) != len(pending):
            return tuple(
                check_denied() if entry is None else check_unavailable("batch-length-mismatch")
                for entry in plan
            )

        results: list[CheckResult] = []
        for entry in plan:
            if entry is None:
                results.append(check_denied())
            elif len(entry) == 1:
                results.append(checked[entry[0]])
            else:
                results.append(
                    _combine_anyone(checked[entry[0]], checked[entry[1]], checked[entry[2]])
                )
        return tuple(results)

    async def rebuild(
        self,
        registry: ResourceRegistry,
        statements: Iterable[Statement],
    ) -> Outcome:
        held_statements = tuple(statements)
        for statement in held_statements:
            reason = refusal(statement, registry)
            if reason is not None:
                return denied(reason.value)
        desired = _desired_tuples(registry, held_statements)
        current = await self._client.all_tuples()
        if isinstance(current, CheckResult):
            return unavailable(current.detail)
        to_delete = current - desired
        to_insert = desired - current
        if not to_delete and not to_insert:
            return complete()
        async with self._writing:
            self._writes += 1
            try:
                applied = await self._client.patch_tuples(
                    inserts=sorted(to_insert, key=_tuple_sort_key),
                    deletes=sorted(to_delete, key=_tuple_sort_key),
                )
            finally:
                self._writes += 1
        # From here the store may have changed, so a failure is owed a retry, never «nothing done».
        if applied.status is not OutcomeStatus.COMPLETE:
            return incomplete(applied.detail)
        after = await self._client.all_tuples()
        if isinstance(after, CheckResult):
            return incomplete(after.detail)
        if after != desired:
            return incomplete("readback-mismatch")
        return complete()
