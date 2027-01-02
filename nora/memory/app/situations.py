"""Read use case for `GET /v1/graph/situations` and its query: the situations of a unit that have
not ended, for one member. Every row, link and piece of evidence is what the member authority
admits, asked before any takes a place on a page (contracts.md «Reading»); access is asked again
before release, and a change makes the read unavailable."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import TypeVar, cast, get_args

from nora.domain.api import MAX_PAGE_LIMIT, NamedRoom, Page, Read
from nora.domain.managed import CheckResult
from nora.domain.managed_ports import BindingStore
from nora.memory.app.api_reads import (
    DEFAULT_READ_TIMEOUT_SECONDS,
    ActivePerson,
    NotVisible,
    PrimaryRoom,
    ReleaseGuard,
    RoomKey,
    RoomLabel,
    TextScreen,
    Unsettled,
    in_turns,
    now_utc,
)
from nora.memory.app.member_reads import (
    MemberAccess,
    MemberGraph,
    Walk,
    claim_names,
    named_people,
    raw_text,
    read_twice,
    reasoning,
    row_people,
)
from nora.memory.app.thread_events import span
from nora.memory.app.thread_owed import ShownOwed, shown_owed
from nora.memory.app.thread_places import (
    PlaceIds,
    PlaceKey,
    ShownPlace,
    saved_keys,
    shown_places,
    told_places,
)
from nora.memory.app.thread_shape import chains_of, linked
from nora.memory.domain.events import EventPlace, PartOfDay, places_from_json
from nora.memory.domain.graph import Confidence
from nora.memory.domain.matters import stated_sort, stored_day
from nora.memory.domain.member_scope import shared_room
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadResult, GraphRow
from nora.memory.domain.query_engine import MemberGraphRead as MemberRead
from nora.memory.domain.situations import SituationPlace, SituationsAsked, storable
from nora.memory.domain.threads import (
    is_open,
    is_open_intention,
    is_part,
    is_past,
    is_situation,
    said_at,
)
from nora.memory.domain.word_matches import matches

log = logging.getLogger("nora.memory.situations")

_SOURCE = "graph.situations"
_NEWEST, _BEST = "at desc,id", "named desc,score desc,at desc,id"
#: How many candidates are looked at in one step of a list, and of a search by words; and among how
#: many of the newest that the viewer may see words are looked for.
_STEP, _SEARCHED_AT_ONCE, _SEARCHED = MAX_PAGE_LIMIT + 1, 500, 2000
#: One read's work. A bound here is for what hangs on the rows of one step, far above any real one.
SITUATION_BUDGET = GraphReadBudget(
    anchors=1000, candidates=1000, edges=2000, rows=2000, seconds=5.0)

T = TypeVar("T")


@dataclass(frozen=True)
class ShownIntention:
    """An open intention of Nora's that rests on the situation."""

    id: str
    text: str | None


@dataclass(frozen=True)
class ShownSituation:
    """A situation that has not ended, under the id its row has among the holdings."""

    id: str
    unit: str
    text: str | None
    title: str | None
    summary: str | None
    sort: str | None
    at: datetime | None
    since: datetime | None
    until: datetime | None
    part_of_day: PartOfDay | None
    due: date | None
    places: tuple[ShownPlace, ...]
    owed: ShownOwed | None
    people: tuple[ActivePerson, ...]
    about: tuple[str, ...]
    room: NamedRoom | None
    confidence: Confidence | None
    reasoning: str | None
    intentions: tuple[ShownIntention, ...]
    evidence: tuple[str, ...]
    quiet: bool


@dataclass(frozen=True)
class _Draft:
    """A situation as the snapshot saw it, before the names of its people are looked up."""

    row: GraphRow
    intentions: tuple[GraphRow, ...]
    quiet: bool
    #: The rooms whose name may be shown; none when it was said in a direct room.
    rooms: Collection[RoomKey]
    places: tuple[EventPlace, ...] = ()
    about: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Found:
    drafts: tuple[_Draft, ...]
    complete: bool
    unread: bool
    following: SituationPlace | None = None


class SituationReads:
    def __init__(
        self,
        *,
        graph: MemberGraph,
        bindings: BindingStore,
        viewer_access: MemberAccess,
        screen: TextScreen,
        room_label: RoomLabel | None = None,
        primary_room: PrimaryRoom | None = None,
        place_ids: PlaceIds | None = None,
        clock: Callable[[], datetime] = now_utc,
        read_timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
    ) -> None:
        if read_timeout <= 0:
            raise ValueError("read_timeout must be positive")
        self._graph = graph
        self._viewer_access = viewer_access
        self._room_label = room_label
        self._primary_room = primary_room
        self._place_ids = place_ids
        self._timeout = read_timeout
        self._guard = ReleaseGuard(source=_SOURCE, bindings=bindings, screen=screen, clock=clock)

    async def list_situations(
        self, viewer: str, *, unit: str, asked: SituationsAsked, cursor: str | None = None,
        limit: int = MAX_PAGE_LIMIT,
    ) -> Read[Page[ShownSituation]]:
        """Those that are `asked` for, the newest first, or with words the best match. A cursor
        goes on with the same question; the order is worked out again for each page."""
        tag = asked.tag(unit)
        after = None if cursor is None else SituationPlace.from_cursor(cursor, tag)
        read_so: list[_Found] = []

        async def _answer() -> Page[ShownSituation]:
            # A person is asked for by the id pages give them, so one nobody can name is not found.
            people = await self._guard.active_people((asked.about,)) if asked.about else {}
            found, shown = await self._read(viewer, unit, lambda read, walk: self._page(
                read, walk, asked, bool(people), after, limit))
            read_so.append(found)
            return Page(
                items=shown, order=_NEWEST if asked.words is None else _BEST,
                complete=found.complete,
                next_cursor=found.following.cursor(tag) if found.following else None)

        return await self._answer(_answer, read_so)

    async def get_situation(self, viewer: str, *, situation_id: str) -> Read[ShownSituation]:
        """One by its id, quiet or not, in whichever unit has it for the viewer. Unavailable when
        a unit was not read and no other holds it."""
        read_so: list[_Found] = []

        async def _work(read: MemberRead, walk: Walk) -> _Found:
            drafts = await self._drafts(read, walk, _going_on(
                walk.take(await read.open_rows((situation_id,)))))
            if not drafts:
                raise NotVisible if walk.complete else Unsettled
            drafts = await _with_evidence(read, walk, drafts)
            return _Found(drafts, walk.complete, walk.unread)

        async def _answer() -> ShownSituation:
            if not storable(situation_id):
                raise NotVisible
            access = await self._viewer_access(viewer)
            if isinstance(access, CheckResult):
                raise Unsettled
            unread = False
            for unit in sorted(access.units):
                try:
                    found, (shown,) = await self._read(viewer, unit, _work)
                except NotVisible:
                    continue
                except Exception as exc:  # noqa: BLE001 — not read is unknown, never absent
                    log.error("%s one unit not read: error=%s", _SOURCE, type(exc).__name__)
                    unread = True
                    continue
                read_so.append(found)
                return shown
            raise Unsettled if unread else NotVisible

        return await self._answer(_answer, read_so)

    async def _answer(
        self, work: Callable[[], Awaitable[T]], read_so: list[_Found],
    ) -> Read[T]:
        """Only what was not read is a failed source; a bound that was reached is none."""
        read = await self._guard.answer(
            work, complete=lambda: all(found.complete for found in read_so))
        return replace(read, failed_sources=(_SOURCE,)) if any(
            found.unread for found in read_so) and not read.failed_sources else read

    async def _read(
        self, viewer: str, unit: str, work: Callable[[MemberRead, Walk], Awaitable[_Found]],
    ) -> tuple[_Found, tuple[ShownSituation, ...]]:
        shown: list[ShownSituation] = []

        async def _show(found: _Found, people: Mapping[str, ActivePerson]) -> None:
            # Half of the read's time, so that a slow answer withholds a place and no situation.
            ids = await told_places(self._place_ids, self._timeout / 2, viewer, [
                key for draft in found.drafts for key in saved_keys(draft.places)], source=_SOURCE)
            shown.extend(self._render(unit, draft, people, ids) for draft in found.drafts)

        found, _ = await read_twice(
            self._graph, self._guard, self._viewer_access, self._timeout, SITUATION_BUDGET,
            viewer, unit, lambda read: work(read, Walk()),
            lambda found: (name for draft in found.drafts for name in _names(draft.row)), _show)
        return found, tuple(shown)

    async def _page(
        self, read: MemberRead, walk: Walk, asked: SituationsAsked, person: bool,
        after: SituationPlace | None, limit: int,
    ) -> _Found:
        room = None if asked.room is None else shared_room(
            read.scope, read.snapshot.room_units, asked.room)
        if asked.room is not None and room is None:
            raise NotVisible
        about, aliases, words = asked.about, read.scope.clearance.aliases, asked.words
        kept: list[tuple[SituationPlace, _Draft]] = []
        async with aclosing(read.open_situations(
            room=room, quiet=asked.quiet, thing=None if person else about,
            people=(about, *(old for old, now in aliases.items() if now == about))
            if person and about else (),
            after=(after.at, after.graph_id) if after and words is None else None,
            step=_STEP if words is None else _SEARCHED_AT_ONCE,
        )) as steps:
            if words is not None:
                found = [place for place in await self._ranked(read, walk, steps, words)
                         if after is None or place[0].sort() > after.sort()][:limit + 1]
                drafts = await self._drafts(read, walk, tuple(row for _, row in found))
                kept = [(place, draft) for (place, _), draft in zip(found, drafts, strict=True)]
            else:
                async for step in steps:
                    rows = _going_on(walk.take(step))
                    kept += [(_place(draft.row), draft) for draft in await self._drafts(
                        read, walk, rows) if asked.quiet or not draft.quiet]
                    if len(kept) > limit:
                        break
        page = await _with_evidence(read, walk, tuple(draft for _, draft in kept[:limit]))
        return _Found(page, walk.complete, walk.unread,
                      kept[limit - 1][0] if len(kept) > limit else None)

    async def _ranked(
        self, read: MemberRead, walk: Walk,
        steps: AsyncIterator[GraphReadResult[GraphRow]], words: str,
    ) -> list[tuple[SituationPlace, GraphRow]]:
        """Those whose words as they are shown answer `words`, the best first."""
        # What is stored is never searched: what a match, an order or a weight told of it would
        # give back a coordinate that is masked, or a text that is withheld.
        rows: list[GraphRow] = []
        async for step in steps:
            rows += _going_on(walk.take(step))
            if len(rows) > _SEARCHED:
                walk.complete, rows = False, rows[:_SEARCHED]
                break
        shown = await in_turns(rows, self._shown_words)
        cut = [walk.take(await read.cut_words(texts, singles=singles)) for texts, singles in (
            ((words,), False), (tuple(name for name, _ in shown), True),
            (tuple(every for _, every in shown), True))]
        (asked,), *held = cut
        found = [(replace(_place(row), named=match[0], score=match[1]), row) for row, match in zip(
            rows, matches(asked, list(zip(*held, strict=True))), strict=True) if match is not None]
        return sorted(found, key=lambda one: one[0].sort())

    def _shown_words(self, row: GraphRow) -> tuple[str, str]:
        """What it is called, and everything that is shown of it in words."""
        text = self._text(row)
        names = claim_names(row, text, self._guard.safe_text)
        return names.title or "", "\n".join(filter(None, (names.title, text, names.summary)))

    async def _drafts(
        self, read: MemberRead, walk: Walk, rows: tuple[GraphRow, ...],
    ) -> tuple[_Draft, ...]:
        """Each of `rows` with what hangs on it, as far as both may be seen."""
        now = self._guard.read_clock()
        # A link stays with the version it was made to, so every version of each row is asked.
        owner = {key: head for head, chain in (await chains_of(read, walk, rows)).items()
                 for key in chain}
        links = [(link.source, owner[link.target]) for link in (
            await linked(read, walk, owner, ("rests_on", "draws_on")))[0] if link.target in owner]
        ends = {row.graph_id: row for row in walk.take(
            await read.open_rows(tuple(dict.fromkeys(source for source, _ in links))))}
        hung = {row.graph_id: dict[str, GraphRow]() for row in rows}
        for source, head in links:
            if source in ends and source != head:
                hung[head][source] = ends[source]
        drafts = []
        for row in rows:
            on_it = tuple(hung[row.graph_id][key] for key in sorted(hung[row.graph_id]))
            resting = tuple(one for one in on_it if is_open_intention(one))
            drafts.append(_Draft(row, resting, is_past(
                row, resting, now, read.zone,
                *(one for one in on_it if is_part(one, now, read.zone))),
                () if read.from_direct_room(row) else read.snapshot.rooms,
                _places(row, walk)))
        return tuple(drafts)

    def _render(
        self, unit: str, draft: _Draft, people: Mapping[str, ActivePerson],
        places: Mapping[PlaceKey, str],
    ) -> ShownSituation:
        row, image = draft.row, draft.row.image or {}
        text = self._text(row)
        names = claim_names(row, text, self._guard.safe_text)
        (since, until), part, sure = span(row), image.get("part_of_day"), image.get("confidence")
        return ShownSituation(
            id=row.graph_id, unit=unit, text=text, title=names.title, summary=names.summary,
            sort=stated_sort(image.get("sort")) if text else None, at=said_at(row),
            since=since, until=until,
            part_of_day=cast("PartOfDay", part) if part in get_args(PartOfDay) else None,
            due=stored_day(image.get("due")),
            places=shown_places(draft.places, places, self._guard.safe_text),
            owed=shown_owed(row, people),
            people=row_people(row, people), about=draft.about,
            room=self._guard.room(
                row.origin_room, draft.rooms, self._room_label, self._primary_room),
            confidence=cast("Confidence", sure) if sure in get_args(Confidence) else None,
            reasoning=reasoning(row), evidence=draft.evidence, quiet=draft.quiet,
            intentions=tuple(ShownIntention(one.graph_id, self._text(one))
                             for one in draft.intentions))

    def _text(self, row: GraphRow) -> str | None:
        raw = raw_text(row)
        return self._guard.safe_text(raw) if raw else None


def _going_on(rows: tuple[GraphRow, ...]) -> tuple[GraphRow, ...]:
    """The situations among `rows` that have not ended."""
    return tuple(row for row in rows
                 if is_situation(row) and is_open(row) and row.unavailable is None)


def _place(row: GraphRow) -> SituationPlace:
    if (at := said_at(row)) is None:
        raise Unsettled  # A claim is never without the time it was written.
    return SituationPlace(row.graph_id, at)


def _places(row: GraphRow, walk: Walk) -> tuple[EventPlace, ...]:
    try:
        return places_from_json((row.image or {}).get("places"))
    except ValueError:
        log.warning("%s: the places of a row cannot be read", _SOURCE)
        walk.complete, walk.unread = False, True
        return ()


def _names(row: GraphRow) -> Iterable[str]:
    yield from named_people(row)
    image = row.image or {}
    yield from (who for key in ("owed_by", "owed_to") if isinstance(who := image.get(key), str))


async def _with_evidence(
    read: MemberRead, walk: Walk, drafts: tuple[_Draft, ...],
) -> tuple[_Draft, ...]:
    """Each with the things it is about and the rows it cites, as the holdings tell them."""
    # What the viewer may not see, or no page could send, is not there at all.
    ids = tuple(draft.row.graph_id for draft in drafts)
    cited = [line for line in walk.take(await read.holding_lines(ids)) if line.type == "cites"]
    links, ends = await linked(read, walk, ids, ("about",))
    things = [(link.source, link.target) for link in links if (end := ends.get(link.target))
              is not None and end.kind == "entity" and end.pointer is None]
    now = dict(walk.take(await read.current(tuple(dict.fromkeys(key for _, key in things)))))
    return tuple(replace(
        draft, evidence=tuple(line.target for line in cited
                              if line.source == draft.row.graph_id),
        about=tuple(dict.fromkeys(now[key].graph_id for source, key in things
                                  if source == draft.row.graph_id and key in now)),
    ) for draft in drafts)
