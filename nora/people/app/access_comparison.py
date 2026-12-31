"""Whether two grant stores answer alike, asked over a whole installation. What it returns is
numbers by action and kind of resource, so nobody and no room can be told from it."""

from __future__ import annotations

import asyncio
import itertools
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from nora.domain.access_contract import (
    Action,
    Identity,
    Question,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    ResourceRegistry,
)
from nora.domain.managed import CheckResult, Verdict
from nora.people.domain.grant_store import GrantStore

#: How often a call that differs is asked again, and after how long: a change that was being
#: published meanwhile is no difference.
_AGAIN = 2
_PAUSE_SECONDS = 3.0

#: Asked of everybody in one call, where an answer could be given to the wrong one.
_TOGETHER = (Action.SPEAK, Action.DIRECT)
#: How many questions one call puts, of everybody together.
_IN_ONE_CALL = 5_000


@dataclass(frozen=True)
class Everybody:
    """Every person on record with whether they are suspended, and the ids that are retired."""

    suspended: Mapping[str, bool]
    former: frozenset[str] = frozenset()


ReadEverybody = Callable[[], Awaitable[Everybody]]


class _HeldTree:
    """The tree as it was at the start. A server's listing goes stale by itself, and where a room
    is not registered both stores deny, which would look like agreement."""

    def __init__(self, registry: ResourceRegistry, people: Iterable[Identity]) -> None:
        own = (registry.lookup(ResourceAddress(ResourceKind.DIRECT_ROOM, one.id))
               for one in people)
        held = (*registry.registered(), *(room for room in own if room is not None))
        self._held = {resource.address: resource for resource in held}
        self._primary = registry.primary_unit()

    def lookup(self, address: ResourceAddress) -> RegisteredResource | None:
        return self._held.get(address)

    def registered(self) -> tuple[RegisteredResource, ...]:
        return tuple(self._held.values())

    def primary_unit(self) -> ResourceAddress | None:
        return self._primary

    def direct_room_identity(self, address: ResourceAddress) -> Identity | None:
        direct = address.kind is ResourceKind.DIRECT_ROOM and address in self._held
        return Identity(address.key) if direct else None


@dataclass
class Tally:
    """Of the questions of one action on one kind of resource, how the two answered."""

    allowed: int = 0
    denied: int = 0
    only_record_allows: int = 0
    only_published_allows: int = 0
    unread: int = 0

    def count(self, record: Verdict, published: Verdict) -> None:
        """One question and its two answers."""
        if Verdict.UNAVAILABLE in (record, published):
            self.unread += 1
        elif record is published:
            self.allowed += record is Verdict.ALLOWED
            self.denied += record is Verdict.DENIED
        else:
            self.only_record_allows += record is Verdict.ALLOWED
            self.only_published_allows += published is Verdict.ALLOWED

    @property
    def differing(self) -> int:
        return self.only_record_allows + self.only_published_allows


@dataclass
class Comparison:
    people: int
    former: int
    resources: int
    by: dict[tuple[Action, ResourceKind], Tally] = field(default_factory=dict)

    @property
    def differing(self) -> int:
        return sum(tally.differing for tally in self.by.values())

    @property
    def unread(self) -> int:
        return sum(tally.unread for tally in self.by.values())


async def compare_access(
    record: GrantStore, published: GrantStore, registry: ResourceRegistry,
    everybody: ReadEverybody,
) -> Comparison:
    """Every person, every retired id, nobody and somebody unknown, on every resource, for every
    action: what somebody may say or write directly of all together, as the bridges' list asks."""
    now, unknown = await everybody(), Identity(f"unknown-{uuid.uuid4()}")
    askers = (*map(Identity, sorted({*now.suspended, *now.former})), None, unknown)
    tree = _HeldTree(registry, (one for one in askers if one is not None))
    resources = tree.registered()
    found = Comparison(
        people=len(now.suspended), former=len(now.former), resources=len(resources))
    left: list[Sequence[Question]] = []

    async def ask(questions: Sequence[Question], *, last: bool) -> None:
        both = await _both(record, published, questions, tree, now, unknown)
        if not last and any(ours is not theirs or ours is Verdict.UNAVAILABLE
                            for _, ours, theirs in both):
            # The whole call again: who else is asked about in it may be what is wrong.
            left.append(questions)
            return
        for question, ours, theirs in both:
            by = found.by.setdefault((question.action, question.resource.kind), Tally())
            by.count(ours, theirs)

    for asker in askers:
        await ask([Question(asker, False, action, resource.address)
                   for resource in resources for action in Action if action not in _TOGETHER],
                  last=False)
    for part in itertools.batched((
            Question(asker, False, action, resource.address) for resource in resources
            for action in _TOGETHER for asker in askers), _IN_ONE_CALL):
        await ask(part, last=False)
    for attempt in range(1, _AGAIN + 1):
        if not left:
            break
        await asyncio.sleep(_PAUSE_SECONDS)
        now = await everybody()
        again, left[:] = tuple(left), []
        for questions in again:
            await ask(questions, last=attempt == _AGAIN)
    return found


async def _both(
    record: GrantStore, published: GrantStore, questions: Sequence[Question],
    tree: ResourceRegistry, everybody: Everybody, unknown: Identity,
) -> list[tuple[Question, Verdict, Verdict]]:
    """The grants are told who is suspended, as they are today; the record has to find it."""
    # Nobody asks the grants about a retired id: they should know no more of one than of a stranger.
    told = [
        replace(one, suspended=one.sender is not None
                and everybody.suspended.get(one.sender.id, False))
        for one in questions]
    ours: Sequence[CheckResult] = await record.ask([
        replace(one, sender=unknown)
        if one.sender is not None and one.sender.id in everybody.former else one
        for one in questions], tree)
    theirs: Sequence[CheckResult] = await published.ask(told, tree)
    return [(question, mine.verdict, other.verdict)
            for question, mine, other in zip(questions, ours, theirs, strict=True)]
