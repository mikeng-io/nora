"""Whom a unit's posts show, for one member: which of the posts may be shown to them at all, and
the people named in each. A name needs a live sighting and somebody who may be named now. Access
is asked first, and again after everything the answer rests on was read."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Generic, Protocol, TypeVar

from nora.domain.changes import Change, ChangeView
from nora.domain.managed import CheckResult
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    ReleaseGuard,
    TextScreen,
    Unsettled,
    now_utc,
)
from nora.memory.app.member_reads import MemberAccess, MemberGraph, access_key
from nora.memory.domain.holding_notices import HoldingsView
from nora.memory.domain.member_scope import shows_roomless
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime

log = logging.getLogger("nora.memory.member_posts")

T = TypeVar("T")

# ponytail: a page's posts with some 40 people named in each; past that, names are left out.
_BUDGET = GraphReadBudget(
    anchors=2000, candidates=2000, revision_hops=1, edges=1, rows=2000, seconds=4.0)


class _Standing(Protocol):
    @property
    def ids(self) -> tuple[str, ...]: ...

    @property
    def standing(self) -> str: ...

    @property
    def refused(self) -> frozenset[str]: ...


#: How each person stands in a unit now: `nameable`, `unreadable`, or anything else for never.
Standings = Callable[[str, Collection[str]], Awaitable[Mapping[str, _Standing]]]


@dataclass(frozen=True)
class NameablePerson(ActivePerson):
    """Somebody who may be named in a unit now; `ids` is every id they are known by, `refused`
    the pictures they are never named on, whatever names their post."""

    ids: tuple[str, ...]
    refused: frozenset[str]


@dataclass(frozen=True)
class PostPeople:
    """Who posted, or None when they can no longer be named, and who is named in it."""

    poster: ActivePerson | None
    named: tuple[NameablePerson, ...]


@dataclass(frozen=True)
class SeenPosts(Generic[T]):
    """What was loaded, and by graph id the posts of it the member may see. `named` is false when
    nobody could be named at all, `complete` also when only somebody could not. `access` is what
    the member could read then, for `MemberPosts.still`."""

    loaded: T
    posts: Mapping[str, PostPeople]
    named: bool
    complete: bool
    access: object = None


class MemberPosts:
    """`standings` says who may be named; None while recognition is off, and nobody is."""

    def __init__(
        self, *, graph: MemberGraph, viewer_access: MemberAccess, bindings: BindingStore,
        screen: TextScreen, standings: Standings | None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._graph = graph
        self._viewer_access = viewer_access
        self._standings = standings
        self._clock = clock
        self._timeout = read_timeout
        self._guard = ReleaseGuard(
            source="files.media", bindings=bindings, screen=screen, clock=clock)

    async def nameable(self, unit: str, person_id: str) -> NameablePerson | None:
        """A person who may be named in `unit` now, else None: off, away and unknown are
        alike, and are asked about alike. Raises when it cannot be read."""
        if self._standings is None:
            return None
        async with asyncio.timeout(self._timeout):
            found = (await self._standings(unit, (person_id,)))[person_id]
            active = await self._guard.active_people((person_id,))
        if found.standing == "unreadable":
            raise Unsettled
        if found.standing != "nameable" or not active:
            return None
        person = active[person_id]
        return NameablePerson(person.id, person.name, found.ids, found.refused)

    async def read(
        self, viewer: str, unit: str, load: Callable[[], Awaitable[T]],
        posters: Callable[[T], Mapping[str, str]], *, naming: bool = True,
    ) -> SeenPosts[T] | None:
        """`load` once the viewer is found to read `unit`, then say which of the posts it names
        (graph id to poster) they may see, and with `naming` whom those show, where that can be
        read. None when the unit's posts are not theirs to see; raises when that is unsettled."""
        async with asyncio.timeout(self._timeout):
            before = await self._viewer_access(viewer)
        if isinstance(before, CheckResult):
            raise Unsettled
        if unit not in before.units:
            return None
        loaded = await load()
        by = posters(loaded)
        async with asyncio.timeout(None) as limit:
            time = GraphReadTime(self._clock())
            async with self._graph.open_member(unit, viewer, time, _BUDGET) as read:
                limit.reschedule(asyncio.get_running_loop().time() + self._timeout)
                if not shows_roomless(read.scope):
                    return None
                opened = await read.open_rows(tuple(by), projection="structure")
                shown = [row.graph_id for row in opened.values if not row.deleted_source]
                sighted = (await read.sighted(tuple(shown))
                           if naming and self._standings is not None and shown else None)
        if opened.status != "ok":
            raise Unsettled
        posts, complete = {post: PostPeople(None, ()) for post in shown}, not naming
        if naming:
            try:
                async with asyncio.timeout(self._timeout):
                    if sighted is not None and sighted.status != "ok":
                        raise Unsettled
                    posts, complete = await self._people(
                        unit, {post: by[post] for post in shown},
                        dict(sighted.values) if sighted is not None else {})
            except Exception as exc:  # noqa: BLE001 - a picture is shown without its names
                log.warning("files.media names not read: %s", type(exc).__name__)
                naming = False
        async with asyncio.timeout(self._timeout):
            after = await self._viewer_access(viewer)
        if isinstance(after, CheckResult) or access_key(after) != access_key(read.snapshot):
            raise Unsettled
        return SeenPosts(loaded, posts, named=naming, complete=complete, access=access_key(after))

    async def still(self, viewer: str, access: object) -> bool:
        """Whether the member may read exactly what they could when `read` gave that `access`:
        asked last before a write that rests on it. Raises when nobody can say."""
        async with asyncio.timeout(self._timeout):
            now = await self._viewer_access(viewer)
        if isinstance(now, CheckResult):
            raise Unsettled
        return access_key(now) == access

    async def _people(
        self, unit: str, by: Mapping[str, str], sighted: Mapping[str, tuple[str, ...]],
    ) -> tuple[dict[str, PostPeople], bool]:
        """Whom each post may name, and whether everybody sighted could be asked about."""
        standing = await self._standing(unit, {p for ids in sighted.values() for p in ids})
        nameable = {p for p, s in standing.items() if s.standing == "nameable"}
        people = await self._guard.active_people(sorted({*by.values(), *nameable}))
        return {
            post: PostPeople(people.get(poster), tuple({
                people[p].id: NameablePerson(
                    people[p].id, people[p].name, standing[p].ids, standing[p].refused)
                for p in sighted.get(post, ()) if p in nameable and p in people}.values()))
            for post, poster in by.items()
        }, all(s.standing != "unreadable" for s in standing.values())

    async def _standing(self, unit: str, people: Collection[str]) -> Mapping[str, _Standing]:
        return await self._standings(unit, people) if self._standings and people else {}


@dataclass(frozen=True)
class PostsView:
    """The units whose posts one person may see."""

    units: frozenset[str]

    def sees(self, change: Change) -> bool:
        return change.scope[0] in self.units

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, PostsView) or not earlier.units <= self.units

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, PostsView) and not self.units <= earlier.units


def posts_view(holdings: HoldingsView) -> PostsView:
    """Whose posts a person may see, from the scopes the holdings feed asked for."""
    return PostsView(frozenset(
        unit for unit, scope in holdings.scopes.items() if shows_roomless(scope)))
