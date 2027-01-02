"""An item match makes its intention due once per new matching item its room may show."""

# ruff: noqa: F811 - pytest resolves imported fixture names.

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora import memory
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import circles_from_persons
from nora.domain.lineage import PRESENCE, ROW, SOCIAL, Lineage, LineageEntry, message, unresolved
from nora.domain.live import LiveSequence
from nora.domain.resource_registry import PolicyRegistry
from nora.domain.social_stream import SocialItem
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    EXPIRED_COVERAGE,
    PRESENCE_EVENT,
    REGISTRY,
    WATCH_RESULT,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    SOCIAL_ITEM,
    SOCIAL_ITEM_STATE,
    SOCIAL_POLL,
)
from nora.infra.sql.social_item_writes import SocialItemWrites
from nora.memory.adapters import condition_matcher as condition_matcher_module
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.condition_matcher import SqlIntentionBatch
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.acts import Outcome
from nora.memory.domain.conditions import decode_condition_trigger
from nora.memory.wire import condition_matcher
from nora.persons import Life360Membership, PersonRef, Persons
from nora.policy import Conversation, Policy
from tests.builders import HONG_KONG
from tests.infra.test_condition_matcher import _endings, _health, _intention, _platform_act
from tests.infra.test_item_registration import (
    _AT,
    _CIRCLE,
    _PERSON,
    _ROOM,
    _UNIT,
    _registration,
    engine,  # noqa: F401
)

_DM = "test-direct-room"
_HOME = "item:generated-home-place"
_PRESENCE = Lineage.of({ROW: (LineageEntry(PRESENCE, _PERSON),)}).to_json()
_SOCIAL = Lineage.of({ROW: (LineageEntry(SOCIAL, _PERSON),)}).to_json()


async def _register(conn, table: sa.Table, graph_id: str, kind: str = "item") -> None:
    await conn.execute(REGISTRY.insert().values(
        id=graph_id, unit=_UNIT, kind=kind, table_name=table.name))


class _Rooms:
    """The policy holder a running process re-reads: a room's location can be turned off."""

    def __init__(self, *, location: bool = True) -> None:
        self.location = location

    def rooms(self) -> tuple[Conversation, ...]:
        people = frozenset({_PERSON})
        return (
            Conversation("signal", frozenset({_ROOM}), people, primary_id=_ROOM, unit=_UNIT,
                         location=self.location),
            Conversation("signal", frozenset({_DM}), people, primary_id=_DM, unit=_UNIT),
        )

    @property
    def registry(self) -> PolicyRegistry:
        return Policy(self.rooms()).registry

    def units(self) -> tuple[str, ...]:
        return (_UNIT,)

    def tells_across_rooms(self, unit: str) -> bool:
        return Policy(self.rooms()).tells_across_rooms(unit)


def _persons(*, social: bool = True) -> Persons:
    return Persons(
        {_PERSON: PersonRef(_PERSON, "Generated")}, {},
        life360=(Life360Membership(_PERSON, "test-member", _CIRCLE),),
        _social_off=frozenset() if social else frozenset({_PERSON}),
    )


def _identity(rooms: _Rooms, persons: Persons | None = None) -> AdmissionIdentity:
    return AdmissionIdentity(persons or _persons(), rooms)  # type: ignore[arg-type]


def _queries(engine, rooms: _Rooms, persons: Persons):
    """The graph query engine every pass reads through, as composition builds it."""
    access = IdentityAccess.for_files(persons, rooms)  # type: ignore[arg-type]
    lineage = LineagePolicy.from_policy(
        rooms, access=access, mode="on", content_checks=False,  # type: ignore[arg-type]
        circles=LiveSequence(lambda: circles_from_persons(persons)),
    )
    return memory.wire.graph_query_engine(engine, access, lineage, zone=HONG_KONG)


@dataclass
class _World:
    engine: object
    rooms: _Rooms

    def matcher(self, *, social: bool = True):
        persons = _persons(social=social)
        return condition_matcher(
            self.engine, _queries(self.engine, self.rooms, persons), _identity(self.rooms, persons),
        )

    async def due(self) -> list[str | None]:
        return [stimulus.occurrence for stimulus in await SqlGraphStimuli(self.engine).read(_UNIT)
                if stimulus.kind == "intention_due"]

    async def insert(self, table: sa.Table, graph_id: str, at, **values) -> None:
        async with self.engine.begin() as conn:
            await _register(conn, table, graph_id)
            await conn.execute(sa.insert(table).values(
                graph_id=graph_id, unit=_UNIT, asserted_at=at, occurred_at=at, **values))

    async def arrival(self, graph_id: str, at, *, place: str | None = _HOME, proved=True,
                      lineage=_PRESENCE) -> None:
        ms = int(at.timestamp() * 1000)
        await self.insert(
            PRESENCE_EVENT, graph_id, at, subject_id=_PERSON, person_id=_PERSON,
            circle_id=_CIRCLE, event="stay_began", episode_ts=ms, at_ts=ms,
            source_healthy=proved, proof_from_ts=ms, proof_to_ts=ms, lineage=lineage,
            exposure="location",
        )
        if place is None:
            return
        async with self.engine.begin() as conn:
            build = await conn.scalar(sa.select(ROLLUP_BUILD.c.id).where(
                ROLLUP_BUILD.c.status == "current"))
            if build is None:
                build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
                    code_version="generated", params_sha256="", status="current",
                ).returning(ROLLUP_BUILD.c.id))
            place_id = await conn.scalar(sa.select(PRESENCE_DERIVED_PLACES.c.id).where(
                PRESENCE_DERIVED_PLACES.c.graph_id == place))
            if place_id is None:
                await _register(conn, PRESENCE_DERIVED_PLACES, place, "aggregate")
                place_id = await conn.scalar(sa.insert(PRESENCE_DERIVED_PLACES).values(
                    subject_id=_PERSON, circle_id=_CIRCLE, lat=0.0, lng=0.0, radius_m=50.0,
                    source_kind="home", place_confidence=1.0, first_seen_ts=ms, last_seen_ts=ms,
                    build_id=build, build_lineage=_PRESENCE, graph_id=place, unit=_UNIT,
                    asserted_at=at, lineage=_PRESENCE, exposure="location",
                ).returning(PRESENCE_DERIVED_PLACES.c.id))
            await _register(conn, PRESENCE_STAYS, f"{graph_id}:stay", "aggregate")
            await conn.execute(sa.insert(PRESENCE_STAYS).values(
                subject_id=_PERSON, person_id=_PERSON, circle_id=_CIRCLE, started_ts=ms,
                ended_ts=ms, lat=0.0, lng=0.0, radius_m=50.0, fix_count=3, place_id=place_id,
                build_id=build, build_lineage=_PRESENCE, graph_id=f"{graph_id}:stay",
                unit=_UNIT, asserted_at=at, lineage=_PRESENCE, exposure="location",
            ))

    async def post(
        self, graph_id: str, at, *, lineage=_SOCIAL, origin_room=None, **values,
    ) -> None:
        await self.insert(
            SOCIAL_ITEM, graph_id, at, network="x", item_id=graph_id, person=_PERSON,
            account="generated-account", source_kind="post", taken_at=at, seen_at=at,
            origin="poll", lineage=lineage, origin_room=origin_room, **values,
        )

    async def recorded(self, item_id: str) -> str:
        """A post written as the social poller writes it; its graph id."""
        writes = SocialItemWrites(self.engine, registration=_registration())
        assert await writes.insert_item(
            SocialItem("x", item_id, "generated-account", "post", _AT, None,
                       caption="Generated caption", alt_text=None, media=()),
            person=_PERSON, origin="poll", seen_at=_AT,
        )
        async with self.engine.begin() as conn:
            return await conn.scalar(sa.select(SOCIAL_ITEM.c.graph_id).where(
                SOCIAL_ITEM.c.item_id == item_id))


@pytest.fixture
async def world(engine):
    await _health(engine, "presence", "up", scope=_CIRCLE, at=_AT - timedelta(minutes=1))
    await _health(engine, "social.x", "up", at=_AT - timedelta(minutes=1))
    async with engine.begin() as conn:
        # The subject is still recorded: the matcher reads that on the real clock.
        recorded = datetime.now(UTC)
        ms = int(recorded.timestamp() * 1000)
        await conn.execute(sa.insert(PRESENCE_FIXES).values(
            circle_id=_CIRCLE, person_id=_PERSON, unit=_UNIT, ts=ms, lat=0.0, lng=0.0,
            wire_state="live", recorded_at=ms))
        await _register(conn, SOCIAL_POLL, "item:generated-poll")
        await conn.execute(sa.insert(SOCIAL_POLL).values(
            network="x", person=_PERSON, stage="probe", outcome="unchanged", unit=_UNIT,
            graph_id="item:generated-poll", asserted_at=recorded))
    return _World(engine, _Rooms())


def _trigger(family="presence", kind="stay_began", where=None, about=_PERSON):
    value = {"family": family, "about": about, "kind": kind}
    return {"kind": "condition", "form": "item_match",
            "value": {**value, **({"where": where} if where is not None else {})}}


_ARRIVING_HOME = _trigger(where=[{"field": "place", "op": "equals", "value": _HOME}])


async def _repeating(engine, trigger=_ARRIVING_HOME) -> None:
    """A maintain intention with a drop-when deadline: it fires on every match until then."""
    await _intention(engine, "waiting", "untyped", "While it holds.", mode="maintain",
                     drop=("deadline", {"at": "2099-01-01T00:00:00+00:00"}), trigger=trigger)


async def test_a_repeating_trigger_fires_once_per_new_item_and_never_twice_for_one(world):
    await _repeating(world.engine)
    matcher = world.matcher()
    await world.arrival("item:first", _AT + timedelta(minutes=1))
    await matcher.run_once()
    await matcher.run_once()
    assert await world.due() == ["item:first"]
    await world.arrival("item:second", _AT + timedelta(minutes=2))
    await matcher.run_once()
    assert await world.due() == ["item:first", "item:second"]


async def test_an_item_recorded_before_the_intention_opened_never_fires(world):
    await world.arrival("item:before", _AT - timedelta(seconds=1))
    await world.arrival("item:opening", _AT)
    await _repeating(world.engine)
    matcher = world.matcher()
    await matcher.run_once()
    assert await world.due() == []
    await world.arrival("item:after", _AT + timedelta(seconds=1))
    await matcher.run_once()
    assert await world.due() == ["item:after"]


async def test_a_one_shot_achieve_fires_once_and_ends_after_its_delivery(world):
    await _intention(world.engine, "waiting", "act_event", {"own_delivery": True},
                     trigger=_ARRIVING_HOME)
    matcher = world.matcher()
    await world.arrival("item:first", _AT + timedelta(minutes=1))
    await matcher.run_once()
    assert (await world.due(), await _endings(world.engine)) == (["item:first"], {"waiting": None})
    act = _platform_act()
    act = replace(act, authority=replace(act.authority, unit=_UNIT, intention="waiting"))
    await _health(world.engine, "signal", "up")
    store = SqlActStore(world.engine, _registration())
    assert await store.reserve(act)
    await store.observe(act, Outcome("done"))
    await world.arrival("item:second", _AT + timedelta(minutes=2))
    await matcher.run_once()
    await matcher.run_once()
    assert (await world.due(), await _endings(world.engine)) == (
        ["item:first"], {"waiting": "achieved"})


@pytest.mark.parametrize(("where", "fires"), [
    ([{"field": "place", "op": "equals", "value": _HOME}], True),
    ([{"field": "place", "op": "equals", "value": "item:generated-work-place"}], False),
    ([{"field": "place", "op": "present"}], True),
    ([], True),
], ids=["home", "elsewhere", "any-place", "any-arrival"])
async def test_presence_compares_the_derived_place_of_the_stay_the_event_bounds(
    world, where, fires,
):
    await _repeating(world.engine, _trigger(where=where))
    await world.arrival("item:arrival", _AT + timedelta(minutes=1))
    await world.matcher().run_once()
    assert await world.due() == (["item:arrival"] if fires else [])


async def test_an_unhealthy_or_unproved_source_fires_nothing(world):
    await _repeating(world.engine)
    matcher = world.matcher()
    await world.arrival("item:unproved", _AT + timedelta(minutes=1), proved=False)
    await matcher.run_once()
    assert await world.due() == []
    await _health(world.engine, "presence", "down", scope=_CIRCLE, at=_AT + timedelta(minutes=2))
    await world.arrival("item:during-outage", _AT + timedelta(minutes=3))
    await matcher.run_once()
    assert await world.due() == []
    await _health(world.engine, "presence", "up", scope=_CIRCLE, at=_AT + timedelta(minutes=4))
    await matcher.run_once()
    assert await world.due() == ["item:during-outage"]


@pytest.mark.parametrize(("state", "truth"), [
    ("healthy", "false"), ("expired", "unknown"), ("down", "unknown"), ("matched", "true"),
])
async def test_no_match_is_false_only_while_the_source_is_healthy_and_held(world, state, truth):
    await world.arrival("item:earlier", _AT - timedelta(minutes=1))
    if state == "down":
        await _health(world.engine, "presence", "down", scope=_CIRCLE, at=_AT)
    if state == "expired":
        async with world.engine.begin() as conn:
            await conn.execute(sa.insert(EXPIRED_COVERAGE).values(
                unit=_UNIT, source=PRESENCE_EVENT.name, identity=_PERSON,
                **{"from": _AT + timedelta(minutes=1), "to": _AT + timedelta(minutes=1)}))
    if state == "matched":
        await world.arrival("item:later", _AT + timedelta(minutes=1))
    intention = {"unit": _UNIT, "id": "waiting", "asserted_at": _AT, "origin_room": _ROOM}
    condition = decode_condition_trigger(_ARRIVING_HOME)
    async with world.engine.begin() as conn:
        batch = SqlIntentionBatch(
            conn, SqlCognitiveGraph(world.engine),
            queries=_queries(world.engine, world.rooms, _persons()), rooms=_identity(world.rooms),
        )
        result = await batch.evaluate(intention, condition, trigger=True)
    assert result.truth == truth
    assert (result.witness.graph_id if result.witness else None) == (
        "item:later" if truth == "true" else None)


async def test_a_presence_trigger_stops_firing_after_the_room_turns_location_off(world):
    await _repeating(world.engine)
    matcher = world.matcher()
    await world.arrival("item:first", _AT + timedelta(minutes=1))
    await matcher.run_once()
    assert await world.due() == ["item:first"]
    world.rooms.location = False
    await world.arrival("item:second", _AT + timedelta(minutes=2))
    await matcher.run_once()
    assert await world.due() == ["item:first"]


async def test_an_item_from_a_direct_room_never_fires_a_group_room_trigger(world):
    await _repeating(world.engine, _trigger("social", "post"))
    direct = Lineage.of({ROW: (unresolved(f"signal:{_DM}"),)}).to_json()
    await world.post("item:direct", _AT + timedelta(minutes=1), lineage=direct,
                     origin_room=f"signal:{_DM}")
    await world.post("item:public", _AT + timedelta(minutes=2))
    await world.matcher().run_once()
    assert await world.due() == ["item:public"]


async def test_a_post_the_poller_recorded_fires_unless_its_author_opted_out(world):
    await _repeating(world.engine, _trigger("social", "post"))
    post = await world.recorded("generated-post")
    await world.matcher(social=False).run_once()
    assert await world.due() == []
    await world.matcher().run_once()
    assert await world.due() == [post]


@pytest.mark.parametrize(("network", "fires"), [("X", True), ("Instagram", False)])
async def test_a_post_matches_its_network_as_it_is_shown(world, network, fires):
    await _repeating(world.engine, _trigger("social", "post", [
        {"field": "network", "op": "equals", "value": network}]))
    await world.post("item:post", _AT + timedelta(minutes=1))
    await world.matcher().run_once()
    assert await world.due() == (["item:post"] if fires else [])


async def test_an_operator_item_never_fires(world):
    await _repeating(world.engine, _trigger("social", "post"))
    await world.post("item:operator", _AT + timedelta(minutes=1), exposure="operator")
    await world.post("item:public", _AT + timedelta(minutes=2))
    await world.matcher().run_once()
    assert await world.due() == ["item:public"]


async def test_a_post_its_source_withdrew_before_the_tick_never_fires(world):
    await _repeating(world.engine, _trigger("social", "post"))
    withdrawn = await world.recorded("generated-withdrawn")
    visible = await world.recorded("generated-visible")
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
            network="x", item_id="generated-withdrawn", source_state="gone"))
    await world.matcher().run_once()
    assert withdrawn not in await world.due()
    assert await world.due() == [visible]


async def test_items_the_room_may_not_show_never_hide_a_later_one(world, monkeypatch):
    monkeypatch.setattr(condition_matcher_module, "_ITEM_PAGE", 2)
    await _repeating(world.engine, _trigger("social", "post"))
    # Two full pages, the first sharing one instant: the page turns on the key, not the time.
    for index, minutes in enumerate((1, 1, 1, 2)):
        await world.post(f"item:operator-{index}", _AT + timedelta(minutes=minutes),
                         exposure="operator")
    await world.post("item:public", _AT + timedelta(minutes=3))
    await world.matcher().run_once()
    assert await world.due() == ["item:public"]


async def test_items_that_do_not_match_are_never_opened(world, monkeypatch):
    await _repeating(world.engine)
    for index in range(3):
        await world.arrival(f"item:elsewhere-{index}", _AT + timedelta(minutes=index + 1),
                            place="item:generated-work-place")
    await world.arrival("item:home", _AT + timedelta(minutes=5))
    pages = []
    seek = condition_matcher_module.item_keys

    async def seen(*args, **kwargs):
        pages.append(tuple(key.graph_id for key in await seek(*args, **kwargs)))
        return await seek(*args, **kwargs)

    monkeypatch.setattr(condition_matcher_module, "item_keys", seen)
    await world.matcher().run_once()
    assert (pages, await world.due()) == ([("item:home",)], ["item:home"])


async def test_an_arrival_whose_stay_was_revoked_never_blocks_a_later_one(world):
    await _repeating(world.engine, _trigger(where=[{"field": "place", "op": "present"}]))
    revoked = _AT + timedelta(minutes=1)
    await world.arrival("item:revoked", revoked, place="item:generated-old-place")
    ms = int(revoked.timestamp() * 1000)
    async with world.engine.begin() as conn:
        # As a forgotten location fix marks the rollups derived from it.
        await conn.execute(sa.select(sa.func.nora_mark_presence_rollups(
            _UNIT, _PERSON, sa.cast(ms, sa.BigInteger), sa.cast(ms, sa.BigInteger),
            sa.func.now(), False)))
    await world.matcher().run_once()
    assert await world.due() == []
    await world.arrival("item:later", _AT + timedelta(minutes=2))
    await world.matcher().run_once()
    assert await world.due() == ["item:later"]


async def test_without_a_room_check_an_item_match_never_fires(world):
    await _repeating(world.engine, _trigger("social", "post"))
    await world.post("item:public", _AT + timedelta(minutes=1))
    await condition_matcher(world.engine).run_once()
    assert await world.due() == []
    await world.matcher().run_once()
    assert await world.due() == ["item:public"]


_ENTITY = "item:generated-watched-entity"
_EDGE = "edge:generated-watch"


async def _watch(world, *, kind="page") -> None:
    graph = SqlCognitiveGraph(world.engine)
    await graph.create(ENTITY, {
        "id": _ENTITY, "unit": _UNIT, "kind": "entity", "basis": "inferred", "state": "admitted",
        "reasoning": "deduced", "confidence": "high",
        "writer": "fixture", "exposure": "internal", "name": "Generated source",
        "source_ref_kind": kind, "source_ref_value": "https://public.example/source",
        "lineage": Lineage.of({ROW: (message(f"signal:{_ROOM}"),)}).to_json(),
        "asserted_at": _AT,
    })
    await graph.create(EDGE, {
        "id": _EDGE, "unit": _UNIT, "kind": "edge", "basis": "committed", "state": "live",
        "writer": "fixture", "exposure": "internal", "type": "watches", "src_id": "waiting",
        "dst_id": _ENTITY, "asserted_at": _AT,
    })
    await _health(world.engine, f"watch.{kind}", "ok", scope=_ENTITY, at=_AT)


async def _result(world, index: int, **values) -> None:
    lineage = Lineage.of({ROW: (LineageEntry("message", origin=f"signal:{_ROOM}"),)}).to_json()
    await world.insert(WATCH_RESULT, f"item:result-{index}", _AT + timedelta(minutes=index),
                       watch_edge=_EDGE, content_hash=str(index), lineage=lineage,
                       origin_room=_ROOM, **values)


async def test_a_record_less_watch_fires_on_each_change_of_its_own_watched_entity(world):
    await _repeating(world.engine, _trigger("watch", "changed", about=_ENTITY))
    await _watch(world)
    for index in (1, 2):
        await _result(world, index)
    await world.matcher().run_once()
    await world.matcher().run_once()
    assert await world.due() == ["item:result-1", "item:result-2"]


async def test_a_result_of_a_retired_watch_target_never_fires(world):
    await _repeating(world.engine, _trigger("watch", "changed", about=_ENTITY))
    await _watch(world)
    await _result(world, 1)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(ENTITY).where(ENTITY.c.id == _ENTITY).values(state="retired"))
    await world.matcher().run_once()
    assert await world.due() == []
