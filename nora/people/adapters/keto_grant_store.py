"""Ory Keto adapter for `GrantStore`: evaluates the access contract over batch checks and
rebuilds containment and statements in force via atomic `PATCH /admin/relation-tuples`."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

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
#: The stamp: every publish that changes grants replaces it in the same transaction, with one
#: entry per write counter key it reached. No permit reads the `Identity` namespace, so it
#: confers nothing on anyone.
_STAMP = ("Identity", "grants", "stamp")
_STAMP_FILTER = dict(zip(("namespace", "object", "relation"), _STAMP, strict=True))
#: More subjects than this are marked as everyone, so the stamp stays one small read.
_STAMP_MAX_SUBJECTS = 50
#: An answer is kept while the stamp stands, which every publish replaces. Only an edit made in
#: Keto by hand moves no stamp, so an answer is asked again after this long whatever it says.
_HELD_SECONDS = 60.0
#: What a publish says it replaced when it found no stamp, or entries that do not agree.
_NO_VALUE = "none"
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


def _stamp_key(key: str | None) -> str:
    """Everyone, or a subject under a prefix, so no subject id spells everyone."""
    return "everyone" if key is _EVERYONE else f"subject:{key}"


@dataclass(frozen=True)
class _Stamp:
    """A publish's value, the value it replaced, and the keys it reached."""

    value: str
    replaced: str
    keys: frozenset[str]


def _stamp_of(rows: frozenset[RelationTuple]) -> _Stamp | None:
    """The one stamp these entries make, or None: there is none, or they do not agree."""
    parts: set[tuple[str, str]] = set()
    keys: set[str] = set()
    for row in rows:
        # The value and the one it replaced are hex or `none`, so the key keeps any colon.
        fields = (row.subject_id or "").split(":", 2)
        if len(fields) != 3 or not all(fields[:2]):
            return None
        parts.add((fields[0], fields[1]))
        keys.add(fields[2])
    if len(parts) != 1:
        return None
    ((value, replaced),) = parts
    return _Stamp(value, replaced, frozenset(keys))


def _stamp_rows(reached: frozenset[str | None], replaced: str) -> frozenset[RelationTuple]:
    subjects = {key for key in reached if key is not _EVERYONE}
    if _EVERYONE in reached or len(subjects) > _STAMP_MAX_SUBJECTS:
        keys = {_stamp_key(_EVERYONE)}
    else:
        keys = {_stamp_key(key) for key in subjects} or {"nobody"}
    value = uuid.uuid4().hex
    return frozenset(
        RelationTuple(*_STAMP, subject_id=f"{value}:{replaced}:{key}") for key in keys
    )


def _passed_by(
    before: frozenset[RelationTuple], after: frozenset[RelationTuple], mine: frozenset[str]
) -> bool:
    """One publish landed between the reads, and it reached none of these keys."""
    # Never true from no stamp: «replaced none» can repeat, once an older version clears one.
    earlier, later = _stamp_of(before), _stamp_of(after)
    return (
        earlier is not None and later is not None and later.replaced == earlier.value
        and not later.keys & mine
    )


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

    def __init__(
        self, client: KetoClient, *, clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._clock = clock
        self._writing = asyncio.Lock()
        #: Per subject id, and `_EVERYONE` for all: odd while a write that reaches it is in
        #: flight, moved on twice per such write. Keys are never dropped, so none reads back.
        self._writes: dict[str | None, int] = {_EVERYONE: 0}
        #: What Keto answered under one stamp, and since when. Never an answer it did not give.
        self._held: dict[RelationTuple, CheckResult] = {}
        self._held_at: frozenset[RelationTuple] = frozenset()
        self._held_since = 0.0
        #: Checks under way, by stamp and tuples: whoever asks the same meanwhile waits along.
        self._checking: dict[
            tuple[frozenset[RelationTuple], tuple[RelationTuple, ...]],
            asyncio.Task[tuple[CheckResult, ...]]] = {}

    async def ask(
        self,
        questions: Sequence[Question],
        registry: ResourceRegistry,
    ) -> tuple[CheckResult, ...]:
        # Kept only if no write reaching it (for an identity it asks about, or for everyone) was in
        # flight or began meanwhile: in this process by its counters, in any by the stamp, which
        # names whom its publish reached. Overtaken again and again, or unreadable, it fails closed.
        if not questions:
            return ()
        pending, plan, asked = self._plan(questions, registry)
        if not pending:
            return _answers((), plan)
        keys = (_EVERYONE, *sorted(asked))
        mine = frozenset(_stamp_key(key) for key in keys)
        for attempt in range(_ASK_TRIES):
            if attempt:
                await asyncio.sleep(_ASK_RETRY_PAUSE_SECONDS)
            start = self._counts(keys)
            if any(count % 2 for count in start):
                continue
            # Read anew each try: one from before the pause would refuse the write it waited for.
            before = await self._client.all_tuples(**_STAMP_FILTER)
            if isinstance(before, CheckResult):
                return _answers(tuple(before for _ in pending), plan)
            held = self._held_under(before)
            missing = tuple(row for row in pending if row not in held)
            if not missing:
                if self._counts(keys) == start:
                    return _answers(tuple(held[row] for row in pending), plan)
                continue
            fresh = dict(zip(missing, await self._check_once(before, missing), strict=True))
            after = await self._client.all_tuples(**_STAMP_FILTER)
            if isinstance(after, CheckResult):
                return _answers(tuple(after for _ in pending), plan)
            if self._counts(keys) == start and (after == before or _passed_by(before, after, mine)):
                if after == before:
                    self._hold(before, fresh)
                return _answers(tuple(fresh.get(row) or held[row] for row in pending), plan)
        return tuple(check_unavailable("grants-changing") for _ in questions)

    def _held_under(
        self, stamp: frozenset[RelationTuple],
    ) -> dict[RelationTuple, CheckResult]:
        """What is known under this stamp; a change to another's rights ends none of it."""
        held, now = _stamp_of(self._held_at), _stamp_of(stamp)
        if held is None or now is None or self._clock() - self._held_since >= _HELD_SECONDS:
            return {}
        if (stamp != self._held_at and now.replaced == held.value
                and _stamp_key(_EVERYONE) not in now.keys):
            self._held = {row: answer for row, answer in self._held.items()
                          if _stamp_key(row.subject_id) not in now.keys}
            self._held_at = stamp
        return dict(self._held) if stamp == self._held_at else {}

    def _hold(
        self, stamp: frozenset[RelationTuple], fresh: dict[RelationTuple, CheckResult],
    ) -> None:
        if _stamp_of(stamp) is None:
            return
        now = self._clock()
        if stamp != self._held_at or now - self._held_since >= _HELD_SECONDS:
            self._held, self._held_at, self._held_since = {}, stamp, now
        self._held.update(
            (row, answer) for row, answer in fresh.items()
            if answer.verdict is not Verdict.UNAVAILABLE)

    async def _check_once(
        self, stamp: frozenset[RelationTuple], pending: tuple[RelationTuple, ...],
    ) -> tuple[CheckResult, ...]:
        """One check for all who ask the same at once; each reads the stamp again after it."""
        if _stamp_of(stamp) is None:
            return await self._check(list(pending))
        key = (stamp, pending)
        task = self._checking.get(key)
        if task is None:
            task = asyncio.create_task(self._check(list(pending)))
            self._checking[key] = task
            task.add_done_callback(lambda _: self._checking.pop(key, None))
        # One who stops waiting does not end the check for the others.
        return await asyncio.shield(task)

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
        checked = await self._client.batch_check(pending)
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
        stamp = _stamp_of(stamps)
        to_delete = current - stamps - desired
        to_insert = desired - current
        if not to_delete and not to_insert and (stamp is not None or not stamps):
            return complete()
        reached = _reach(to_insert | to_delete)
        fresh = _stamp_rows(reached, stamp.value if stamp is not None else _NO_VALUE)
        desired |= fresh
        async with self._writing:
            self._moved(reached)
            try:
                applied = await self._client.patch_tuples(
                    inserts=sorted(to_insert | fresh, key=_tuple_sort_key),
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
