"""What a query over holdings counts towards its bounds, on real Postgres: rows that are given and
nothing else, whatever keeps the others back; and what it says where time is over first
(docs/design/cognition/retrieval.md «The walk»)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa

from nora.doctrine.loader import DoctrineStore
from nora.documents.wire import context_screen
from nora.domain.api import ReadOutcome
from nora.domain.lineage import (
    ACQUAINTANCE,
    PRESENCE,
    ROW,
    Lineage,
    LineageEntry,
    message,
    said,
    unresolved,
)
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_EXCHANGE, REGISTRY
from nora.infra.sql.graph_revocations import exchange_revoked
from nora.infra.sql.schema import MESSAGES
from nora.instructions.reload import DirectoryWatcher
from nora.memory.adapters import (
    query_engine_holdings,
    query_engine_shown,
    query_engine_walk,
)
from nora.memory.app.holdings import HoldingReads
from nora.memory.app.member_reads import OutsideGraph
from nora.obs.metrics import Metrics
from nora.policy import Policy
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_before_they_joined import KNOWN, _access, _entity, _link
from tests.infra.test_graph_holdings import NOW, ago, claim, edge, forget
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_holdings_items import message as line
from tests.infra.test_graph_holdings_items import row
from tests.infra.test_graph_threads import A, B, _Bindings, _Graph, _screen, said_in
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT
from tests.test_doctrine_loader import write as doctrine_file

HERE = said_in(ROOM)
SEEN, MORE = 6, 10


def _from(*entries: LineageEntry) -> Any:
    return Lineage.of({ROW: entries}).to_json()


class _World:
    """Ten rows that a reader is given until they are kept back, for one of the reasons no
    statement can tell."""

    viewer = A
    fields: ClassVar[dict[str, Any]] = {}

    def __init__(self, scenario: Any) -> None:
        self.scenario, self.kept = scenario, False

    async def write(self, number: int) -> str:
        return await claim(self.scenario, f"claim:more-{number}", at=ago(minutes=number + 1),
                           content={"text": f"Dinner is at {number}"}, **self.fields)

    async def keep_back(self) -> None:
        self.kept = True

    def graph(self) -> _Graph:
        return _Graph(self.scenario)


class _SocialOff(_World):
    """Posts of B, who then turns social reading off."""

    async def write(self, number: int) -> str:
        at = ago(minutes=number + 1)
        return await row(
            self.scenario, "social_item", f"item:more-{number}", room=None, at=at, people=(B,),
            network="instagram", item_id=f"post-{number}", person=B, account="fixture-account",
            source_kind="post", taken_at=at, seen_at=at, origin="poll",
            caption=f"Dinner is at {number}")

    def graph(self) -> _Graph:
        graph = _Graph(self.scenario)
        graph.bindings.social[B] = not self.kept
        return graph


class _ToldOfAnAcquaintance(_World):
    """Notes about somebody who then turns out to be B, who reads."""

    viewer = B
    fields: ClassVar[dict[str, Any]] = {
        "lineage": _from(message(HERE), LineageEntry(ACQUAINTANCE, KNOWN))}

    async def keep_back(self) -> None:
        await _entity(self.scenario, KNOWN)
        await _link(self.scenario)

    def graph(self) -> _Graph:
        return _Graph(self.scenario, _access(self.scenario))


class _ToldLocation(_World):
    """Notes of where B was, who then stops sharing that."""

    fields: ClassVar[dict[str, Any]] = {"exposure": "location",
              "lineage": _from(message(HERE), LineageEntry(PRESENCE, subject=B))}

    def __init__(self, scenario: Any) -> None:
        super().__init__(scenario)
        rooms = tuple(replace(room, location=True) for room in scenario.policy.rooms())
        scenario.policy = Policy(rooms, _primary=UNIT, _by_id={
            (room.platform, room.primary_id): room for room in rooms})

    def graph(self) -> _Graph:
        circle = frozenset({A} if self.kept else {A, B})
        return _Graph(self.scenario, managed_member_access(
            self.scenario.persons, policy=self.scenario.policy, circles={"circle": circle})[1])


class _Unplaced(_World):
    """Notes with a source that then cannot be placed any more."""

    fields: ClassVar[dict[str, Any]] = {"lineage": _from(message(HERE))}

    async def keep_back(self) -> None:
        async with self.scenario.engine.begin() as conn:
            for table, key in ((CLAIM, CLAIM.c.id), (EDGE, EDGE.c.dst_id)):
                await conn.execute(sa.update(table).where(key.like("claim:more-%")).values(
                    lineage=_from(unresolved(None))))


WORLDS = {"social opt-out": _SocialOff, "acquaintance": _ToldOfAnAcquaintance,
          "told location": _ToldLocation, "unplaced source": _Unplaced}
#: Where somebody was never leaves Nora at all.
CASES = [(by, kind) for kind in WORLDS for by in ("person", "client")
         if (by, kind) != ("client", "told location")]


@pytest.fixture(params=CASES, ids=lambda case: f"{case[1]}, {case[0]}")
def asked(request: Any, scenario: Any) -> tuple[_World, Callable[..., Awaitable[Any]]]:
    """A world, and how its reader asks it."""
    by, kind = request.param
    world = WORLDS[kind](scenario)

    async def ask(**query: Any) -> Any:
        graph = world.graph()
        read = await HoldingReads(
            graph=OutsideGraph(graph.engine) if by == "client" else graph.engine,
            bindings=_Bindings(), viewer_access=graph.ask, screen=_screen(), read_timeout=60,
        ).list_found(world.viewer, unit=UNIT, **query)
        assert read.outcome is ReadOutcome.OK and not read.failed_sources
        return read.payload
    return world, ask


async def test_rows_that_are_kept_back_never_take_the_place_of_what_words_find(
    asked, scenario, monkeypatch,
):
    """More rows than a search ranks, all newer: they are found until they are kept back, and then
    the answer is what it was before there were any."""
    world, ask = asked
    for number in range(SEEN):
        await claim(scenario, f"claim:seen-{number}", content={"text": f"Dinner was good {number}"},
                    at=ago(hours=5 + number))
    # Steps shorter than what is kept back, so that it fills several.
    monkeypatch.setattr(query_engine_shown, "_STEP", 4)
    monkeypatch.setattr(query_engine_shown, "RANKED_ROWS", SEEN)
    before = await ask(words="dinner")
    assert ([one.id for one in before.items], before.limits) == (
        [f"claim:seen-{number}" for number in range(SEEN)], ())
    more = {await world.write(number) for number in range(MORE)}
    # While they are given they do fill it, and with room for all of them each is found.
    assert "search" in (await ask(words="dinner")).limits
    with monkeypatch.context() as change:
        change.setattr(query_engine_shown, "RANKED_ROWS", 100)
        assert more <= {one.id for one in (await ask(words="dinner")).items}
    await world.keep_back()
    world.kept = True
    assert await ask(words="dinner") == before


async def test_links_that_are_kept_back_never_take_the_place_of_one_that_is_given(
    asked, scenario, monkeypatch,
):
    """More links than are followed of one row, all newer than the one to its neighbour."""
    world, ask = asked
    for key in ("claim:start", "claim:near"):
        await claim(scenario, key, at=ago(hours=9))
    await edge(scenario, "claim:start", "claim:near", "draws_on", at=ago(hours=9))
    monkeypatch.setattr(query_engine_walk, "_AT_ONCE", 3)
    monkeypatch.setattr(query_engine_walk, "_STEP", 2)
    monkeypatch.setattr(query_engine_walk, "LINKS_FOLLOWED", 4)
    before = await ask(ids=("claim:start",))
    assert ([one.id for one in before.items], before.limits) == (
        ["claim:start", "claim:near"], ())
    for number in range(MORE):
        await edge(scenario, "claim:start", await world.write(number), "draws_on",
                   at=ago(minutes=number + 1), **world.fields)
    full = await ask(ids=("claim:start",))
    assert "links" in full.limits and "claim:near" not in {one.id for one in full.items}
    with monkeypatch.context() as change:
        change.setattr(query_engine_walk, "LINKS_FOLLOWED", 100)
        assert len((await ask(ids=("claim:start",))).items) == MORE + 2
    await world.keep_back()
    world.kept = True
    assert await ask(ids=("claim:start",)) == before


async def test_lines_that_are_kept_back_never_take_the_place_of_one_that_is_given(
    asked, scenario, monkeypatch,
):
    """More lines than a row is given with or has looked at together, all before the one that stays:
    they are given until they are kept back, and then nothing tells of them."""
    world, ask = asked
    for key in ("claim:start", "claim:near"):
        await claim(scenario, key, at=ago(hours=9))
    await edge(scenario, "claim:start", "claim:near", "draws_on", id="edge:z")
    monkeypatch.setattr(query_engine_holdings, "LINES_PER_ROW", 2)
    monkeypatch.setattr(query_engine_holdings, "LINES_EXAMINED_PER_ROW", 3)

    async def start() -> tuple[Any, tuple[str, ...]]:
        page = await ask(ids=("claim:start",), limit=1)
        return page.items[0].lines, tuple(one for one in page.limits if one != "rows")
    before = await start()
    assert ([line.to for line in before[0]], before[1]) == (["claim:near"], ())
    for number in range(MORE):
        await edge(scenario, "claim:start", await world.write(number), "draws_on",
                   id=f"edge:a-{number}", **world.fields)
    lines, limits = await start()
    assert (len(lines), "claim:near" in {line.to for line in lines}, limits) == (
        2, False, ("lines",))
    await world.keep_back()
    world.kept = True
    assert await start() == before


async def _talks(scenario: Any, count: int) -> None:
    """`count` talks of two messages that say what is asked, the last of them with a rare word."""
    for key in ("item:one", "item:two"):
        await line(scenario, key, "Said in the group")
    ids = [(number, f"aggregate:talk-{number:05}") for number in range(count)]
    links = [(key, to, f"edge:{key}:{to}") for _, key in ids for to in ("item:one", "item:two")]
    planes = {"unit": UNIT, "basis": "computed", "state": "live", "exposure": "external",
              "writer": "fixture", "origin_room": HERE, "lineage": [said(HERE).to_json()]}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": key, "unit": UNIT, "kind": kind, "table_name": table}
            for kind, table, keys in (("aggregate", "graph_exchange", [key for _, key in ids]),
                                      ("edge", "edge", [key for *_, key in links]))
            for key in keys])
        await conn.execute(sa.insert(GRAPH_EXCHANGE), [{
            **planes, "graph_id": key, "kind": "aggregate", "identities": [A], "platform": "signal",
            "conversation_id": ROOM, "first_ts": number, "first_id": number, "last_ts": number,
            "last_id": number, "members": ["item:one", "item:two"],
            "text": f"Ana: dinner {'zebra' if number == count - 1 else 'again'}\nBen: yes",
            **dict.fromkeys(("occurred_at", "asserted_at", "valid_from"),
                            NOW - timedelta(minutes=number))} for number, key in ids])
        await conn.execute(sa.insert(EDGE), [
            {**planes, "id": key, "kind": "edge", "type": "cites", "src_id": source,
             "dst_id": to, "asserted_at": NOW} for source, to, key in links])


def _reads(graph: Any, screen: Any = None) -> HoldingReads:
    return HoldingReads(graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask,
                        screen=screen or _screen(), read_timeout=60)


async def test_more_talks_than_are_ranked_are_a_limit_and_a_rare_word_is_still_found(scenario):
    """2,500 talks hold the one word, and the oldest of all alone holds the other."""
    await _talks(scenario, 2500)
    reads = _reads(_Graph(scenario))
    page = await reads.list_found(A, unit=UNIT, words="dinner", limit=5)
    assert (page.outcome, page.payload.limits) == (ReadOutcome.OK, ("search", "rows"))
    assert [one.id for one in page.payload.items][:2] == [
        "aggregate:talk-00000", "aggregate:talk-00001"]
    rare = await reads.list_found(A, unit=UNIT, words="dinner zebra", limit=5)
    assert rare.payload.items[0].id == "aggregate:talk-02499"
    assert "search" in rare.payload.limits


async def test_a_query_looks_at_the_doctrine_once_and_at_an_edit_of_it_the_next_time(
    scenario, monkeypatch, tmp_path,
):
    """However many texts it screens, though to ask for the doctrine lists and dates its files."""
    kept_back = "always say where the fixture lamp was bought and by whom it was carried home"
    doctrine_file(tmp_path, "identity.md", name="soul", order=10, applies="always")
    store = DoctrineStore(tmp_path, canary="CANARY", metrics=Metrics(), reload="mtime")
    looked, look = list[None](), DirectoryWatcher.fingerprint
    monkeypatch.setattr(DirectoryWatcher, "fingerprint", lambda self: (
        looked.append(None), look(self))[1])
    reads = _reads(_Graph(scenario), context_screen(
        content_checks=True, doctrine_store=lambda: store, canary="CANARY"))

    async def ask(words: str) -> Any:
        looked.clear()
        page = await reads.list_found(A, unit=UNIT, words=words)
        return page.outcome, len(looked)
    await claim(scenario, "claim:lamp", content={"text": f"The lamp: {kept_back}"})
    store.get(applies_to="cognition")
    assert await ask("lamp") == (ReadOutcome.OK, 1)
    await _talks(scenario, 40)
    assert await ask("dinner") == (ReadOutcome.OK, 1)
    doctrine_file(tmp_path, "identity.md", name="soul", order=10, applies="always",
                  body=kept_back)
    # Once to see that it changed, and as often as an edit is looked at while it is taken in.
    assert (await ask("lamp"))[0] is ReadOutcome.NOTHING_FOUND
    assert await ask("dinner") == (ReadOutcome.OK, 1)


def _hurried(graph: Any, left: float) -> Any:
    """`graph`, with `left` seconds of each read to look for rows in."""
    opens = graph.engine.open_member

    @asynccontextmanager
    async def open_member(*args: Any, **how: Any) -> AsyncIterator[Any]:
        async with opens(*args, **how) as read:
            session = read._session
            session._deadline = (
                asyncio.get_running_loop().time() + session._budget.seconds / 4 + left)
            yield read
    graph.engine.open_member = open_member
    return graph


_ASLEEP = sa.text("(SELECT pg_sleep(8)) IS NOT NULL")


@pytest.mark.parametrize(("slow", "left"), [(True, 2.0), (False, -1.0)])
async def test_a_search_that_time_ends_gives_no_answer(scenario, monkeypatch, slow, left):
    """Never an empty page, a limit or that there is nothing: nobody knows what was missed."""
    await claim(scenario, "claim:shown", content={"text": "Dinner was good"})
    if slow:
        monkeypatch.setattr(query_engine_shown, "_searchable", lambda _: (_ASLEEP,))
    reads = _reads(_hurried(_Graph(scenario), left))
    for query in ({}, {"ids": ("claim:shown",)}):
        page = await reads.list_found(A, unit=UNIT, words="dinner", **query)
        assert (page.outcome, page.payload) == (ReadOutcome.UNAVAILABLE, None)


async def test_a_slow_search_leaves_what_is_read_after_it_its_time(scenario, monkeypatch):
    """The short limit of its last step would end a statement that the read has time for."""
    await claim(scenario, "claim:shown", content={"text": "Dinner was good"})
    graph = _hurried(_Graph(scenario), 3.0)
    opens = graph.engine.open_member

    @asynccontextmanager
    async def open_member(*args: Any, **how: Any) -> AsyncIterator[Any]:
        async with opens(*args, **how) as read:
            whole = read.open_rows

            async def slowly(*keys: Any, **as_: Any) -> Any:
                await read._session._conn.execute(sa.text("SELECT pg_sleep(1.6)"))
                return await whole(*keys, **as_)
            read.open_rows = slowly
            yield read
    graph.engine.open_member = open_member
    page = await _reads(graph).list_found(A, unit=UNIT, words="dinner")
    assert (page.outcome, page.failed_sources) == (ReadOutcome.OK, ())
    assert [one.id for one in page.payload.items] == ["claim:shown"]


async def test_lines_that_time_ends_are_said_to_be_unread(scenario, monkeypatch):
    """Those that were read are given, and none of this is a limit that was reached."""
    await claim(scenario, "claim:start")
    for name, room in (("a", ROOM), ("b", OTHER_ROOM), ("c", ROOM)):
        await edge(scenario, "claim:start", await claim(scenario, f"claim:{name}", room=room),
                   "draws_on", id=f"edge:{name}")
    monkeypatch.setattr(query_engine_holdings, "LINES_PER_ROW", 1)
    leaving, steps = query_engine_holdings.outbound_edge_ids, list[int]()

    async def slow(conn: Any, unit: str, sources: Any, cap: int) -> Any:
        steps.append(cap)
        if len(steps) > 1:
            await conn.execute(sa.text("SELECT pg_sleep(8)"))
        return await leaving(conn, unit, sources, cap)
    monkeypatch.setattr(query_engine_holdings, "outbound_edge_ids", slow)
    page = await _reads(_hurried(_Graph(scenario, seconds=16), 3.0)).list_found(
        A, unit=UNIT, ids=("claim:start",))
    start = page.payload.items[0]
    assert (len(steps), start.id, [line.to for line in start.lines]) == (
        2, "claim:start", ["claim:a"])
    assert {one.id for one in page.payload.items} == {"claim:start", "claim:a", "claim:c"}
    assert (page.complete, page.payload.complete, page.payload.limits, page.failed_sources) == (
        False, False, (), ("graph.holdings.lines",))


@pytest.mark.parametrize("slow", [True, False])
async def test_a_walk_that_time_ends_is_said_and_leaves_what_was_found(
    scenario, monkeypatch, slow,
):
    """Postgres ends it in time, or it is not begun, so the connection still opens the rows."""
    for key in ("claim:start", "claim:near"):
        await claim(scenario, key)
    await edge(scenario, "claim:start", "claim:near", "draws_on")
    if slow:
        monkeypatch.setattr(query_engine_walk, "_ends_given", lambda _: (_ASLEEP,))
    page = await _reads(_hurried(_Graph(scenario), 2.0 if slow else -1.0)).list_found(
        A, unit=UNIT, ids=("claim:start",))
    assert ([one.id for one in page.payload.items], page.payload.limits) == (["claim:start"], ())
    assert (page.complete, page.failed_sources) == (False, ("graph.holdings.walk",))


async def test_a_talk_is_taken_back_exactly_when_the_database_says_so(scenario):
    """`exchange_revoked` asks what the function of the database asks, by another way."""
    for key in ("item:stands", "item:hidden", "item:forgotten"):
        await line(scenario, key, "Said in the group")
    await forget(scenario, "item:forgotten")
    talks = {"aggregate:whole": ["item:stands"], "aggregate:none": [],
             "aggregate:hidden": ["item:stands", "item:hidden"],
             "aggregate:forgotten": ["item:forgotten", "item:stands"],
             "aggregate:unknown": ["item:stands", "item:never"]}
    for key, members in talks.items():
        await row(scenario, "graph_exchange", key, platform="signal", conversation_id=ROOM,
                  first_ts=0, first_id=0, last_ts=0, last_id=0, text="Ana: said", members=members)
    x = GRAPH_EXCHANGE.c
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == "item:hidden").values(
            hidden_at=1))
        rows = (await conn.execute(sa.select(
            x.graph_id, exchange_revoked(x.unit, x.members),
            sa.func.nora_exchange_revoked(x.unit, sa.func.to_jsonb(x.members))))).all()
    assert {key: here for key, here, _ in rows} == {key: there for key, _, there in rows} == {
        "aggregate:whole": False, "aggregate:none": False, "aggregate:hidden": True,
        "aggregate:forgotten": True, "aggregate:unknown": True}
