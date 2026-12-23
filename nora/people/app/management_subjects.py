"""Who holds what within one resource of a person's management reach, a page of subjects at
a time (`docs/design/identity/access.md#reading-access`): what `statements` shows for each
resource within it, gathered under each holder."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from nora.domain.access_contract import Action, ResourceAddress, Subject
from nora.domain.api import Caller, InvalidCursorError
from nora.domain.managed import Outcome, complete, unavailable
from nora.domain.managed_ports import (
    BindingStore,
    HeldStatement,
    HeldSubject,
    StatementReads,
    SubjectsAsked,
    TopologySource,
)
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reach import (
    Reach,
    ReachedResource,
    ShownStatement,
    below,
    pending_on,
    read_reach,
    readable_actions,
    shown_on,
    still_held,
)
from nora.people.domain.statement_record import StatementRecord

#: The statements one page carries before it ends early. Fifty people holding ten each, about
#: 75 kB of answer; one person holding more still comes whole, on a page of their own.
STATEMENT_BOUND = 500


@dataclass(frozen=True)
class SubjectsFilter:
    """`within` a resource id; an empty `actions` keeps every action."""

    within: str
    actions: frozenset[Action] = frozenset()
    person: Subject | None = None
    text: str | None = None


@dataclass(frozen=True)
class ShownSubject:
    """A holder with each statement they hold within the scope, by its resource's id."""

    holder: Subject
    name: str
    statements: tuple[tuple[str, ShownStatement], ...]


@dataclass(frozen=True)
class SubjectsPage:
    subjects: tuple[ShownSubject, ...]
    #: The last holder this page read when another page follows, else None.
    after: Subject | None
    #: Whether a space within the scope could not be listed, so a room of it may be missing.
    partial: bool = False


def _cut(found: tuple[HeldSubject, ...], limit: int, bound: int) -> tuple[HeldSubject, ...]:
    """At most `limit` holders, stopping before one would pass `bound` statements; never none."""
    taken: list[HeldSubject] = []
    total = 0
    for item in found[:limit]:
        if taken and total + item.statements > bound:
            break
        taken.append(item)
        total += item.statements
    return tuple(taken)


def _gathered(
    opened: tuple[ReachedResource, ...], rows: tuple[HeldStatement, ...], reach: Reach,
    services: Mapping[str, frozenset[str]], pending: Mapping[ResourceAddress, frozenset[Subject]],
    actions: frozenset[Action],
) -> dict[Subject, list[tuple[str, ShownStatement]]]:
    """Each holder's statements of `actions`, all when empty, read resource by resource as
    `statements` reads one."""
    by_place: dict[ResourceAddress, list[HeldStatement]] = {}
    for row in rows:
        by_place.setdefault(row.statement.resource, []).append(row)
    held: dict[Subject, list[tuple[str, ShownStatement]]] = {}
    for place in opened:
        placed = tuple(by_place.get(place.address, ()))
        for shown in shown_on(place, placed, reach, services, pending[place.address]):
            if not actions or shown.action in actions:
                held.setdefault(shown.holder, []).append((place.id, shown))
    return held


def _order(pair: tuple[str, ShownStatement]) -> tuple[str, str, str]:
    return pair[0], pair[1].action.value, pair[1].effect.value


async def list_subjects(
    caller: Caller, asked: SubjectsFilter, *, after: Subject | None, limit: int,
    topology: TopologySource, authority: AuthorityService, reads: StatementReads,
    record: StatementRecord, bindings: BindingStore, services: Mapping[str, frozenset[str]],
    bound: int = STATEMENT_BOUND,
) -> tuple[Outcome, SubjectsPage | None]:
    """One page of subjects holding a statement the caller may read within `asked.within`.
    None when complete: an id outside reach, or nobody in a scope wholly listed. A cursor whose
    holder the question no longer finds raises `InvalidCursorError`."""
    outcome, reach = await read_reach(caller, topology=topology, authority=authority)
    if reach is None:
        return outcome, None
    top = reach.find(asked.within)
    if top is None:
        return complete(), None
    scope = below(top, reach)
    readable = {place: readable_actions(place, reach) for place in scope}
    opened = tuple(place for place, actions in readable.items() if actions)
    partial = any(not place.listed for place in scope)

    async def nobody() -> tuple[Outcome, SubjectsPage | None]:
        # Nobody found where a space could not be listed is not nobody.
        if not partial:
            return complete(), None
        if not await still_held(reach, authority=authority):
            return unavailable("reach-changed"), None
        return complete(), SubjectsPage(subjects=(), after=None, partial=True)

    if not opened:
        return await nobody()
    pending = await pending_on(
        record, bindings, topology, frozenset(place.address for place in opened))
    if pending is None:
        return unavailable("publication-unknown"), None
    question = SubjectsAsked(
        places={
            place.address: readable[place] & asked.actions if asked.actions else readable[place]
            for place in opened
        },
        person=asked.person, text=asked.text,
    )
    found = await reads.subjects_within(question, after=after, limit=limit + 1)
    if found is None:
        raise InvalidCursorError("invalid subjects cursor")
    page = _cut(found, limit, bound)
    if not page:
        return await nobody()
    # Every action, though only some are shown: a revision names all that the caller may read.
    every = SubjectsAsked(places={place.address: readable[place] for place in opened})
    rows = await reads.statements_of(every, tuple(item.holder for item in page))
    held = _gathered(opened, rows, reach, services, pending, asked.actions)
    subjects = tuple(
        ShownSubject(item.holder, item.name, tuple(sorted(held[item.holder], key=_order)))
        for item in page if item.holder in held
    )
    if not await still_held(reach, authority=authority):
        return unavailable("reach-changed"), None
    if not subjects:
        return await nobody()
    more = len(page) < len(found)
    return complete(), SubjectsPage(
        subjects=subjects, after=page[-1].holder if more else None,
        partial=partial,
    )
