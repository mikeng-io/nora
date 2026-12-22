"""Ory Keto adapter for `GrantStore`: evaluates the access contract over batch checks and
rebuilds containment and statements in force via atomic `PATCH /admin/relation-tuples`."""

from __future__ import annotations

import asyncio
import uuid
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

#: How many rounds of checks one answer asks at most before writes that keep overtaking it make
#: it unavailable, and the pause after an overtaken round that lets a short write land.
_ASK_ROUNDS = 4
_ASK_RETRY_PAUSE_SECONDS = 0.02
#: The stamp: one entry every publish that changes grants replaces in the same transaction. No
#: permit reads the `Identity` namespace, so it confers nothing on anyone.
_STAMP = ("Identity", "grants", "stamp")
_STAMP_FILTER = dict(zip(("namespace", "object", "relation"), _STAMP, strict=True))
#: The write counter every question reads: a write moves it when its change reaches everyone.
_EVERYONE: str | None = None
_Plan = list[tuple[int] | tuple[int, int, int] | None]
_CONTAINMENT = frozenset(kind.value for kinds in PARENT_KINDS.values() for kind in kinds)
#: The only relations on which an entry for `anyone` can change an answer.
_ANYONE_RELATIONS = frozenset(
    f"{effect}_{action.value}" for effect in ("grant", "deny") for action in ANYONE_ACTIONS
)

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


def _reach(rows: Iterable[RelationTuple]) -> frozenset[str | None]:
    """The counters a write moves: everyone's if it can change everyone's answer, or its own."""
    # In strict mode a permit matches only the asker's own id in a statement relation, so an
    # entry Nora never wrote reaches the id it names, and one naming a set reaches nobody.
    reached: set[str | None] = set()
    for row in rows:
        if row.relation in _CONTAINMENT or (
            row.subject_id == ANYONE_SUBJECT_ID and row.relation in _ANYONE_RELATIONS
        ):
            reached.add(_EVERYONE)
        elif row.subject_id is not None:
            reached.add(row.subject_id)
    return frozenset(reached)


def is_stamp(row: RelationTuple) -> bool:
    return (row.namespace, row.object, row.relation) == _STAMP


def _agreed(
    first: Sequence[CheckResult], second: Sequence[CheckResult]
) -> tuple[CheckResult, ...] | None:
    """Two rounds' checks as one, or None when a check available in both changed between them."""
    merged: list[CheckResult] = []
    for earlier, later in zip(first, second, strict=True):
        if Verdict.UNAVAILABLE in (earlier.verdict, later.verdict):
            merged.append(earlier if earlier.verdict is Verdict.UNAVAILABLE else later)
        elif earlier.verdict is not later.verdict:
            return None
        else:
            merged.append(later)
    return tuple(merged)


def _combine_anyone(
    own: CheckResult, everyone: CheckResult, blocked: CheckResult
) -> CheckResult:
    for part in (own, everyone, blocked):
        if part.verdict is Verdict.UNAVAILABLE:
            return part
    if own.allowed or (everyone.allowed and not blocked.allowed):
        return allowed()
    return check_denied()


def _answers(checked: Sequence[CheckResult], plan: _Plan) -> tuple[CheckResult, ...]:
    results: list[CheckResult] = []
    for entry in plan:
        if entry is None:
            results.append(check_denied())
        elif len(entry) == 1:
            results.append(checked[entry[0]])
        else:
            own, everyone, blocked = (checked[index] for index in entry)
            results.append(_combine_anyone(own, everyone, blocked))
    return tuple(results)


class KetoGrantStore(GrantStore):
    """`GrantStore` backed by Ory Keto v26.2.0 (`POST /relation-tuples/batch/check` and
    `PATCH /admin/relation-tuples`)."""

    def __init__(self, client: KetoClient) -> None:
        self._client = client
        self._writing = asyncio.Lock()
        #: Per subject id, and `_EVERYONE` for all: odd while a write that reaches it is in
        #: flight, moved on twice per such write. Keys are never dropped, so none reads back.
        self._writes: dict[str | None, int] = {_EVERYONE: 0}

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        # Kept when the stamp held across the checks, so no publish landed between, or when the
        # checks equal the round before on everything asked; and no write of this process reached
        # them meanwhile. An unreadable stamp is unavailable; none before and after is equal.
        if not questions:
            return ()
        pending, plan, asked = self._plan(questions, registry)
        if not pending:
            return _answers((), plan)
        keys = (_EVERYONE, *sorted(asked))
        stamp = await self._client.all_tuples(**_STAMP_FILTER)
        earlier: tuple[CheckResult, ...] | None = None
        overtaken = False
        for _ in range(_ASK_ROUNDS):
            if overtaken:
                await asyncio.sleep(_ASK_RETRY_PAUSE_SECONDS)
            start = self._counts(keys)
            if any(count % 2 for count in start):
                overtaken, earlier = True, None
                continue
            if isinstance(stamp, CheckResult):
                break
            checked = await self._check(pending)
            before, stamp = stamp, await self._client.all_tuples(**_STAMP_FILTER)
            if isinstance(stamp, CheckResult):
                break
            if self._counts(keys) != start:
                overtaken, earlier = True, None
                continue
            agreed = checked if stamp == before else earlier and _agreed(earlier, checked)
            if agreed:
                return _answers(agreed, plan)
            overtaken, earlier = earlier is not None, checked
        if isinstance(stamp, CheckResult):
            return _answers(tuple(stamp for _ in pending), plan)
        return tuple(check_unavailable("grants-changing") for _ in questions)

    def _plan(
        self, questions: Sequence[Question], registry: ResourceRegistry
    ) -> tuple[list[RelationTuple], _Plan, set[str]]:
        """The tuples to check once each, each question's slots, and the identities asked."""
        tuple_index: dict[RelationTuple, int] = {}
        pending: list[RelationTuple] = []

        def _slot(row: RelationTuple) -> int:
            idx = tuple_index.get(row)
            if idx is None:
                idx = len(pending)
                tuple_index[row] = idx
                pending.append(row)
            return idx

        plan: _Plan = []
        asked: set[str] = set()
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
                asked.add(sid)
                plan.append(
                    (
                        _slot(RelationTuple(namespace, obj, permit, subject_id=sid)),
                        _slot(RelationTuple(namespace, obj, permit, subject_id=ANYONE_SUBJECT_ID)),
                        _slot(RelationTuple(namespace, obj, f"blocked_{permit}", subject_id=sid)),
                    )
                )
            else:
                sid = _subject_id(effective.sender)
                asked.add(sid)
                plan.append((_slot(RelationTuple(namespace, obj, permit, subject_id=sid)),))
        return pending, plan, asked

    async def _check(self, pending: list[RelationTuple]) -> tuple[CheckResult, ...]:
        """One round: every pending tuple checked once, in order."""
        checked = await self._client.batch_check(pending) if pending else ()
        if len(checked) != len(pending):
            return tuple(check_unavailable("batch-length-mismatch") for _ in pending)
        return checked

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
        stamps = frozenset(row for row in current if is_stamp(row))
        to_delete = current - stamps - desired
        to_insert = desired - current
        if not to_delete and not to_insert and len(stamps) <= 1:
            return complete()
        reached = _reach(to_insert | to_delete)
        stamp = RelationTuple(*_STAMP, subject_id=f"stamp:{uuid.uuid4().hex}")
        desired |= {stamp}
        async with self._writing:
            self._moved(reached)
            try:
                applied = await self._client.patch_tuples(
                    inserts=[*sorted(to_insert, key=_tuple_sort_key), stamp],
                    deletes=sorted(to_delete | stamps, key=_tuple_sort_key),
                )
            finally:
                self._moved(reached)
        # From here the store may have changed, so a failure is owed a retry, never «nothing done».
        if applied.status is not OutcomeStatus.COMPLETE:
            return incomplete(applied.detail)
        after = await self._client.all_tuples()
        if isinstance(after, CheckResult):
            return incomplete(after.detail)
        if after != desired:
            return incomplete("readback-mismatch")
        return complete()

    def _counts(self, keys: Sequence[str | None]) -> tuple[int, ...]:
        return tuple(self._writes.get(key, 0) for key in keys)

    def _moved(self, reached: frozenset[str | None]) -> None:
        for key in reached:
            self._writes[key] = self._writes.get(key, 0) + 1
