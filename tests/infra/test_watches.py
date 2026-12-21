"""Watch admission, provider egress and Observe's durable outcomes."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
import sqlalchemy as sa
from aiohttp import web
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.agent.egress import LeakGuard
from nora.app.graph_observe import graph_observe
from nora.doctrine.loader import Doctrine
from nora.domain.fetched_page import FetchedPage
from nora.domain.graph_registration import SourceKind
from nora.domain.graph_stimuli import WATCH_TRIGGERED
from nora.infra.search import TavilySearchProvider
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    INTENTION,
    REGISTRY,
    WATCH_READ,
    WATCH_RESULT,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.fetched_pages import SqlFetchedPageStore
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.schema import FETCHED_PAGES, SOURCE_HEALTH
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.watch_page import (
    ACCOUNT_EVERY,
    ACCOUNT_LIMIT,
    PAGE_EVERY,
    PAGE_LIMIT,
    SocialAccountWatch,
)
from nora.memory.adapters.watch_results import SqlWatchResults
from nora.memory.app.admission import AdmissionService
from nora.memory.app.watches import WatchKind, WatchPoller, WatchRecord
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateEntity,
    Link,
    PassContext,
    Scope,
    SourceReference,
)
from nora.memory.wire import admission
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject import sandbox_as_of
from nora.testing import FakeSocialProvider
from nora.testing.room_slots import FakeRoomSlots
from tests.fakes import FakeClock

_URL = "https://public.example/notice"
_AT = datetime(2026, 1, 1, tzinfo=UTC)
_PASS = PassContext(
    "unit-a",
    "room-a",
    False,
    "wake",
    "fixture",
    "pass",
    "trace",
    "model",
    "code",
    "rule",
    "skill",
    "config",
    "identity",
    "policy",
)


@dataclass
class _World:
    engine: AsyncEngine
    registration: SqlItemRegistration
    admission: AdmissionService

    async def fetch_item(self, url: str = _URL, *, room: str = "room-a") -> str:
        store = SqlFetchedPageStore(self.engine, registration=self.registration)
        await store.put(page=FetchedPage(room, url, "fixture", _AT, _AT + timedelta(days=1), {}))
        async with self.engine.connect() as conn:
            return (
                await conn.scalars(
                    sa.select(FETCHED_PAGES.c.graph_id).where(
                        FETCHED_PAGES.c.conversation_id == room,
                        FETCHED_PAGES.c.url == url,
                    )
                )
            ).one()

    async def rows(self, table: sa.Table, *where) -> list[sa.RowMapping]:
        async with self.engine.connect() as conn:
            return list((await conn.execute(sa.select(table).where(*where))).mappings())

    async def propose(self, url: str, shown: str | None, *, id: str = "target"):
        entity = CreateEntity(
            id=id,
            basis="inferred",
            scope=Scope("unit-a"),
            name="Fixture notice",
            reasoning="deduced",
            confidence="high",
            source_ref=SourceReference("page", url),
            citations=(shown,) if shown else (),
            links=(Link(type="watches", source="maintain", target=id, basis="committed"),),
        )
        (outcome,) = (
            await self.admission.admit(
                (entity,),
                _PASS,
                ("maintain", shown) if shown else ("maintain",),
            )
        ).outcomes
        return outcome

    async def watch(self, url: str = _URL, *, id: str = "target") -> str:
        fetched = await self.fetch_item(url)
        assert await self.propose(url, fetched, id=id) == Stored(id)
        return (await self.rows(EDGE, EDGE.c.type == "watches", EDGE.c.dst_id == id))[0]["id"]

    async def stimuli(self):
        return await SqlGraphStimuli(self.engine).read("unit-a")


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[_World]:
    engine = create_sql_engine(clean_pg_url)
    policy = Policy(
        tuple(
            Conversation(
                "signal",
                frozenset({f"room-{key}"}),
                None,
                primary_id=f"room-{key}",
                unit=f"unit-{key}",
            )
            for key in ("a", "b")
        )
    )
    persons = Persons({}, {})
    guard = LeakGuard(Doctrine((), "", "", "rule", "", 0), "fixture-canary")
    registration = SqlItemRegistration(
        RegistrationScope(policy, persons), RuntimeRevisions({}, policy, persons)
    )
    engine = engine.execution_options(item_registration=registration)
    graph = SqlCognitiveGraph(engine)
    await graph.create(
        INTENTION,
        {
            "id": "maintain",
            "unit": "unit-a",
            "kind": "intention",
            "basis": "committed",
            "writer": "fixture",
            "exposure": "external",
            "state": "open",
            "owner": "nora",
            "owed_to": "nora",
            "form": "maintain",
            "holds_while_form": "predicate",
            "holds_while": {
                "graph_id": "fixture-status",
                "path": ["source_state", "state"],
                "equals": "open",
            },
            "delivery_mode": "when_it_comes_up",
        },
    )
    try:
        yield _World(
            engine, registration, admission(
                engine, persons, policy, guard, content_checks=False, room_slots=FakeRoomSlots({}),
            )
        )
    finally:
        await engine.dispose()


async def test_watch_admission_copies_a_same_unit_fetched_page(world):
    edge = await world.watch()
    (watch,) = await world.rows(EDGE, EDGE.c.id == edge)
    assert (watch["src_id"], watch["dst_id"], watch["state"]) == ("maintain", "target", "live")
    (entity,) = await world.rows(ENTITY, ENTITY.c.id == "target")
    assert (entity["source_ref_kind"], entity["source_ref_value"]) == ("page", _URL)


@pytest.mark.parametrize("kind", [None, "account", "place"])
async def test_watch_admission_refuses_unpollable_targets(world, kind: SourceKind | None):
    await world.watch(id="pollable")
    await SqlCognitiveGraph(world.engine).create(
        ENTITY,
        {
            "id": "other",
            "unit": "unit-a",
            "kind": "entity",
            "basis": "computed",
            "writer": "fixture",
            "exposure": "external",
            "state": "admitted",
            "name": "Fixture source",
            "source_ref_kind": kind,
            "source_ref_value": "fixture-value" if kind else None,
        },
    )
    proposal = AddEdge(
        id="refused",
        basis="committed",
        scope=Scope("unit-a"),
        type="watches",
        source="maintain",
        target="other",
    )
    result = await world.admission.admit((proposal,), _PASS, ("maintain", "other"))
    assert result.outcomes == (Refusal("unpollable_watch_target", "target"),)
    assert await world.rows(EDGE, EDGE.c.id == "refused") == []


@pytest.mark.parametrize("other_unit", [False, True])
async def test_watch_admission_requires_the_exact_url_in_its_unit(world, other_unit):
    if other_unit:
        await world.fetch_item(room="room-b")
    decoy = await world.fetch_item(_URL + "/different")
    assert await world.propose(_URL, decoy) == Refusal("unbacked_page_reference", "source_ref")
    assert await world.rows(ENTITY, ENTITY.c.id == "target") == []
    assert await world.rows(EDGE, EDGE.c.type == "watches") == []
    await world.watch()


@pytest.mark.parametrize("path", ["%2B12025550101", "22.314%2C114.197"])
async def test_watch_admission_refuses_scanner_hits_even_with_a_fetched_page(world, path):
    await world.watch(id="pollable")
    url = f"https://public.example/{path}"
    fetched = await world.fetch_item(url)
    assert await world.propose(url, fetched) == Refusal("unsafe_page_reference", "source_ref")
    assert await world.rows(ENTITY, ENTITY.c.id == "target") == []
    assert await world.rows(EDGE, EDGE.c.dst_id == "target") == []


class _Page:
    def __init__(self, responses: list[str | None]) -> None:
        self._responses = iter(responses)
        self.calls: list[str] = []

    async def __call__(self, url: str) -> str | None:
        assert url.startswith("https://public.example/")
        self.calls.append(url)
        return next(self._responses)


def _poller(world: _World, page: _Page, clock: FakeClock, **kinds: WatchKind) -> WatchPoller:
    return WatchPoller(
        SqlWatchResults(world.engine, world.registration),
        {"page": WatchKind(page, PAGE_EVERY, PAGE_LIMIT), **kinds},
        lambda: datetime.fromtimestamp(clock(), UTC),
    )


async def test_page_watch_sets_its_baseline_then_records_only_changes_at_its_cadence(world):
    edge = await world.watch()
    before = set(await world.stimuli())
    clock, page = FakeClock(_AT.timestamp()), _Page(["first", "first", "second"])
    poller = _poller(world, page, clock)
    await poller.run_once()
    await poller.run_once()
    assert page.calls == [_URL]
    # The first read is the baseline: what the page already said is no news.
    assert await world.rows(WATCH_RESULT) == []
    assert set(await world.stimuli()) == before

    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    assert page.calls == [_URL, _URL]
    assert await world.rows(WATCH_RESULT) == []

    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    (changed,) = await world.rows(WATCH_RESULT)
    assert (changed["watch_edge"], changed["record_key"], changed["record"]) == (edge, None, None)
    assert changed["content_hash"] == sha256(b"second").hexdigest()
    (registry,) = await world.rows(REGISTRY, REGISTRY.c.id == changed["graph_id"])
    assert (registry["kind"], registry["unit"], changed["basis"]) == ("item", "unit-a", "observed")
    (stimulus,) = set(await world.stimuli()) - before
    assert (stimulus.kind, stimulus.graph_id, stimulus.event_kind) == (
        "watched_source_changed", changed["graph_id"], None,
    )


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_observe_never_polls_a_watch_whose_source_was_forgotten(
    world, clean_pg_url, pg_template, mode,
):
    await world.watch()
    retained_url = "https://public.example/unrelated"
    retained = await world.watch(retained_url, id="retained-watch")
    async with world.engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    await SqlMemoryIntake(world.engine, world.registration, SqlCognitiveGraph(world.engine)).forget(
        unit="unit-a", author="generated-person", targets=("target",), at=cut,
    )

    async def check(current):
        clock, page = FakeClock(_AT.timestamp()), _Page(["result one", "result two"])
        await _poller(current, page, clock).run_once()
        assert page.calls == [retained_url]
        assert {row["watch_edge"] for row in await current.rows(WATCH_READ)} == {retained}

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            restored = create_sql_engine(url)
            try:
                await check(replace(world, engine=restored))
            finally:
                await restored.dispose()
    else:
        await check(world)


async def test_watch_failure_records_unhealthy_observation_without_stimulating(world):
    await world.watch()
    before = await world.stimuli()
    clock, page = FakeClock(_AT.timestamp()), _Page([None])
    await _poller(world, page, clock).run_once()
    assert page.calls == [_URL]
    (health,) = await world.rows(SOURCE_HEALTH)
    assert (health["source"], health["scope"], health["outcome"], health["units"]) == (
        "watch.page",
        "target",
        "error",
        ["unit-a"],
    )
    assert await world.rows(WATCH_RESULT) == []
    assert await world.stimuli() == before


async def test_watch_stops_when_maintain_is_ceased(world):
    edge = await world.watch()
    clock, page = FakeClock(_AT.timestamp()), _Page(["first", "unexpected"])
    poller = _poller(world, page, clock)
    await poller.run_once()
    assert page.calls == [_URL]
    before = await world.rows(WATCH_RESULT)
    (intention,) = await world.rows(INTENTION)
    (item,) = await world.rows(FETCHED_PAGES)
    async with world.engine.begin() as conn:
        await SqlCognitiveGraph(world.engine).end_intention_in(
            conn,
            intention,
            "ceased",
            witness_id=item["graph_id"],
            witness_at=_AT,
            witness_scope=item,
            witness_source=FETCHED_PAGES.name,
        )
    assert (await world.rows(EDGE, EDGE.c.id == edge))[0]["state"] == "retired"
    assert (await world.rows(INTENTION))[0]["ending"] == "ceased"
    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    assert page.calls == [_URL]
    assert await world.rows(WATCH_RESULT) == before


async def test_watch_cycle_limits_reads_and_eventually_visits_every_watch(world):
    urls = [f"{_URL}/{i}" for i in range(PAGE_LIMIT + 1)]
    for i, url in enumerate(urls):
        await world.watch(url, id=f"target-{i}")
    clock, page = FakeClock(_AT.timestamp()), _Page(["current"] * (PAGE_LIMIT * 2))
    poller = _poller(world, page, clock)
    await poller.run_once()
    assert len(page.calls) == len(set(page.calls)) == PAGE_LIMIT
    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    assert len(page.calls) == PAGE_LIMIT * 2
    assert set(page.calls) == set(urls)


async def test_observe_extracts_only_the_admitted_url_via_the_local_provider(world, aiohttp_server):
    sent = []

    async def extract(request):
        sent.append(await request.json())
        notice = "current notice" if len(sent) > 1 else "earlier notice"
        return web.json_response(
            {"results": [{"url": _URL, "raw_content": notice}], "failed_results": []}
        )

    app = web.Application()
    app.router.add_post("/extract", extract)
    server = await aiohttp_server(app)
    provider = TavilySearchProvider(
        api_key="local-fixture", extract_url=str(server.make_url("/extract"))
    )
    edge = await world.watch()
    semantic = FakeClock((_AT - timedelta(days=1)).timestamp())
    operational = FakeClock(_AT.timestamp())
    observe = graph_observe(
        world.engine, lambda: datetime.fromtimestamp(semantic(), UTC), Metrics(), provider,
        room_slots=FakeRoomSlots({}),
        operational_clock=lambda: datetime.fromtimestamp(operational(), UTC),
    )
    await observe.tick()
    assert sent == [
        {"urls": [_URL], "extract_depth": "basic", "format": "markdown", "include_images": True}
    ]
    # The semantic clock moving is not the watch's cadence; the operational clock is.
    semantic.advance(PAGE_EVERY.total_seconds())
    await observe.tick()
    assert len(sent) == 1
    operational.advance(PAGE_EVERY.total_seconds())
    await observe.tick()
    assert len(sent) == 2
    (item,) = await world.rows(WATCH_RESULT)
    assert item["watch_edge"] == edge
    assert item["occurred_at"] == _AT + PAGE_EVERY
    assert item["content_hash"] == sha256(b"current notice").hexdigest()


async def _intention(world: _World, id: str, form: str, trigger: dict | None = None) -> None:
    condition = {"graph_id": "fixture-status", "path": ["source_state", "state"], "equals": "open"}
    pair = ("done_when", "done_when_form") if form == "achieve" else (
        "holds_while", "holds_while_form",
    )
    await SqlCognitiveGraph(world.engine).create(INTENTION, {
        "id": id, "unit": "unit-a", "kind": "intention", "basis": "committed",
        "writer": "fixture", "exposure": "external", "state": "open", "owner": "nora",
        "owed_to": "nora", "form": form, pair[1]: "predicate", pair[0]: condition,
        "delivery_mode": "choose_moment" if trigger else "when_it_comes_up", "trigger": trigger,
    })


async def _watch_reference(
    world: _World, kind: SourceKind, value: str, *, id: str, source: str = "maintain",
) -> str:
    """A watched entity and its live watch edge, as admission leaves them."""
    graph, common = SqlCognitiveGraph(world.engine), {
        "unit": "unit-a", "writer": "fixture", "exposure": "external",
    }
    await graph.create(ENTITY, {
        **common, "id": id, "kind": "entity", "basis": "computed", "state": "admitted",
        "name": "Fixture source", "source_ref_kind": kind, "source_ref_value": value,
    })
    await graph.create(EDGE, {
        **common, "id": f"watch-{id}", "kind": "edge", "basis": "committed", "state": "live",
        "type": "watches", "src_id": source, "dst_id": id,
    })
    return f"watch-{id}"


class _Records:
    """A record source's reads, in order; None is a failed read."""

    def __init__(self, reads: list[tuple[WatchRecord, ...] | None]) -> None:
        self._reads = iter(reads)
        self.calls: list[str] = []

    async def __call__(self, value: str) -> tuple[WatchRecord, ...] | None:
        self.calls.append(value)
        return next(self._reads)


def _record(key: str, author: str = "fixture_account") -> WatchRecord:
    return WatchRecord(key, {"kind": "post", "author": author})


async def test_a_record_watch_records_each_new_or_changed_record_as_its_own_item(world):
    edge = await _watch_reference(world, "account", "x:fixture_account", id="account")
    before = set(await world.stimuli())
    records = _Records([
        (_record("1"), _record("2")),
        (_record("3"), _record("1"), _record("2")),
        (_record("3"), _record("1", author="renamed"), _record("2")),
    ])
    clock = FakeClock(_AT.timestamp())
    poller = _poller(world, _Page([]), clock, account=WatchKind(records, PAGE_EVERY, 1))
    for _ in range(3):
        await poller.run_once()
        clock.advance(PAGE_EVERY.total_seconds())
    assert records.calls == ["x:fixture_account"] * 3
    rows = await world.rows(WATCH_RESULT)
    assert [(r["watch_edge"], r["record_key"], r["record"]) for r in rows] == [
        (edge, "3", {"kind": "post", "author": "fixture_account"}),
        (edge, "1", {"kind": "post", "author": "renamed"}),
    ]
    assert len(set(await world.stimuli()) - before) == 2


async def test_a_watch_reads_for_an_open_achieve_intention_and_stops_when_it_ends(world):
    await _intention(world, "achieve", "achieve")
    edge = await _watch_reference(world, "page", _URL, id="page", source="achieve")
    clock, page = FakeClock(_AT.timestamp()), _Page(["first", "unexpected"])
    poller = _poller(world, page, clock)
    await poller.run_once()
    assert page.calls == [_URL]
    (intention,) = await world.rows(INTENTION, INTENTION.c.id == "achieve")
    item = await world.fetch_item()
    (fetched,) = await world.rows(FETCHED_PAGES, FETCHED_PAGES.c.graph_id == item)
    async with world.engine.begin() as conn:
        await SqlCognitiveGraph(world.engine).end_intention_in(
            conn, intention, "achieved", witness_id=item, witness_at=_AT,
            witness_scope=fetched, witness_source=FETCHED_PAGES.name,
        )
    assert (await world.rows(EDGE, EDGE.c.id == edge))[0]["state"] == "retired"
    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    assert page.calls == [_URL]


async def test_each_watch_kind_reads_on_its_own_cadence(world):
    await world.watch()
    await _watch_reference(world, "account", "x:fixture_account", id="account")
    records = _Records([(_record("1"),)] * 2)
    clock, page = FakeClock(_AT.timestamp()), _Page(["same"] * 3)
    poller = _poller(world, page, clock, account=WatchKind(records, 2 * PAGE_EVERY, 1))
    await poller.run_once()
    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    assert (len(page.calls), len(records.calls)) == (2, 1)
    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    assert (len(page.calls), len(records.calls)) == (3, 2)


async def test_a_watch_result_rides_along_only_when_its_intention_has_a_condition_trigger(world):
    trigger = {"kind": "condition", "form": "event_match", "value": {
        "family": "watch", "about": "triggered-page", "kind": "changed",
    }}
    await _intention(world, "triggered", "achieve", trigger)
    plain = await _watch_reference(world, "page", _URL, id="plain-page")
    triggered = await _watch_reference(
        world, "page", f"{_URL}/2", id="triggered-page", source="triggered",
    )
    before = set(await world.stimuli())
    clock, page = FakeClock(_AT.timestamp()), _Page(["first", "first", "second", "second"])
    poller = _poller(world, page, clock)
    await poller.run_once()
    clock.advance(PAGE_EVERY.total_seconds())
    await poller.run_once()
    edges = {r["graph_id"]: r["watch_edge"] for r in await world.rows(WATCH_RESULT)}
    kinds = {edges[s.graph_id]: s.event_kind for s in set(await world.stimuli()) - before}
    assert kinds == {plain: None, triggered: WATCH_TRIGGERED}


async def test_every_read_records_its_outcome_under_the_watched_entity(world):
    await world.watch()
    clock, page = FakeClock(_AT.timestamp()), _Page(["first", "second", None])
    poller = _poller(world, page, clock)
    for _ in range(3):
        await poller.run_once()
        clock.advance(PAGE_EVERY.total_seconds())
    health = await world.rows(SOURCE_HEALTH)
    assert [(h["source"], h["scope"], h["outcome"], h["units"]) for h in health] == [
        ("watch.page", "target", outcome, ["unit-a"]) for outcome in ("ok", "ok", "error")
    ]


class _Social(FakeSocialProvider):
    """Answers each item read with the next scripted answer, as the router would hand it on."""

    def __init__(self, answers: list[dict]) -> None:
        super().__init__()
        self._answers = iter(answers)

    async def read_items(self, *, platform: str, what: str, target: str, limit: int) -> dict:
        self.calls.append((platform, what, target, limit))
        return next(self._answers)


def _posts(*keys: str) -> dict:
    return {"status": "ok", "items": [
        {"id": key, "author": "fixture_account", "likes": int(key)} for key in keys
    ]}


async def test_a_read_the_router_refuses_at_poll_time_is_unhealthy_and_writes_nothing(world):
    await _watch_reference(world, "account", "x:fixture_account", id="account")
    social = _Social([
        _posts("1"), {"status": "refused", "note": "fixture"},
        {"status": "nothing_found", "note": "fixture"}, _posts("2", "1"),
    ])
    kind = WatchKind(SocialAccountWatch(social), ACCOUNT_EVERY, ACCOUNT_LIMIT)
    clock = FakeClock(_AT.timestamp())
    poller = _poller(world, _Page([]), clock, account=kind)
    for _ in range(3):
        await poller.run_once()
        clock.advance(ACCOUNT_EVERY.total_seconds())
    assert social.calls == [("x", "posts", "fixture_account", 10)] * 3
    assert await world.rows(WATCH_RESULT) == []
    health = await world.rows(SOURCE_HEALTH)
    assert [(h["source"], h["scope"], h["outcome"]) for h in health] == [
        ("watch.account", "account", outcome) for outcome in ("ok", "error", "error")
    ]
    # The baseline the refused reads left alone still holds: the next post is news.
    await poller.run_once()
    assert [r["record_key"] for r in await world.rows(WATCH_RESULT)] == ["2"]
