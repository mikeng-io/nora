"""A unit the policy no longer names: nothing works on it, nobody is shown it, and put back it goes
on with what it had, without a word on what came due meanwhile."""

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.graph_observe import graph_observe
from nora.app.usage_api import PassesQuery, UsageQuery, UsageReads
from nora.domain.activity import Session
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.social_stream import ItemCounts, SocialItem
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.activity_schema import HEAD
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_STIMULUS,
    INTENTION,
    INTENTION_VERDICT,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.schema import METADATA
from nora.infra.sql.schema_group_music import MUSIC_WORK
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.infra.sql.usage import CallRow, SqlUsage
from nora.memory import wire
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.domain.wake import WakeGroup, WakePolicy
from nora.music.adapters.store import SqlMusicStore
from nora.obs.metrics import Metrics
from nora.people.adapters.file_backend import FileTopologySource
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing.room_slots import FakeRoomSlots
from tests.infra.test_usage_door import CALL

ON, OFF, PERSON = "unit-that-is-on", "unit-that-is-off", "generated-person"
NOW = datetime(2026, 11, 20, 12, tzinfo=UTC)
LEFT, BACK = NOW - timedelta(days=9), NOW - timedelta(hours=1)
POLICY = WakePolicy(
    quiet_seconds=1, cue_quiet_seconds=1, batch_max=4, max_age_seconds=120, cooldown_seconds=0,
    max_concurrent_sessions=3, backoff_max_seconds=0)


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    yield engine
    await engine.dispose()


def named(engine, *units):
    """Have the policy name these units, as a started process holds it."""
    rooms = tuple(Conversation("signal", frozenset({f"room-{unit}"}), frozenset({PERSON}),
                               primary_id=f"room-{unit}", unit=unit) for unit in units)
    policy = Policy(rooms, _by_id={(room.platform, room.primary_id): room for room in rooms})
    engine.update_execution_options(item_registration=SqlItemRegistration(
        RegistrationScope(policy, Persons({}, {})), SimpleNamespace(current=dict)))
    return policy


async def loaded(engine, at, *units):
    """The policy file as Nora started with it at that time."""
    await SqlRevisionStore(engine).record_config(
        file="policy.toml", path="/generated", loaded_at=at, hostname="generated",
        content="".join(f'[[conversations]]\nunit = "{unit}"\n' for unit in units))


async def plan(engine, unit, name, **fields):
    await SqlCognitiveGraph(engine).create(INTENTION, {
        "id": f"{unit}:{name}", "unit": unit, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal",
        "origin_room": f"signal:room-{unit}", "asserted_at": LEFT - timedelta(days=1),
        "owner": "nora", "owed_to": PERSON, "identities": [PERSON], "form": "achieve",
        "done_when_form": "act_event", "done_when": {"act": "fixture"},
        "delivery_mode": "when_it_comes_up", **fields})


def at_time(at, **repeats):
    return {"delivery_mode": "choose_moment", "trigger": {
        "kind": "time", "at": at.isoformat(), "zone": "UTC", "recurrence": repeats or None}}


async def claim(engine, unit, name, **fields):
    await SqlCognitiveGraph(engine).create(CLAIM, {
        "unit": unit, "id": f"{unit}:{name}", "kind": "claim", "basis": "inferred",
        "state": "live", "writer": "fixture", "exposure": "internal",
        "origin_room": f"signal:room-{unit}", "identities": [PERSON], "part": "fact",
        "content": {"text": "Generated claim."}, "reasoning": "told", "confidence": "low",
        **fields})


async def rows_of(engine, unit):
    """Every row that names the unit, in each table that has one."""
    found = {}
    async with engine.connect() as conn:
        for table in METADATA.sorted_tables:
            for column in ("unit", "units", "unit_key"):
                if column in table.c:
                    of = table.c[column]
                    found[table.name] = sorted(map(str, (await conn.execute(sa.select(table).where(
                        of.contains([unit]) if column == "units" else of == unit))).tuples()))
    return found


async def _seed(engine, unit):
    """Something for each writer that finds its units in stored rows."""
    await plan(engine, unit, "due", **at_time(NOW - timedelta(minutes=5)))
    await plan(engine, unit, "ends", deadline=NOW - timedelta(minutes=5))
    await claim(engine, unit, "expires", valid_to=NOW - timedelta(minutes=5))
    await claim(engine, unit, "dinner", part="situation", sort="plan",
                valid_to=NOW + timedelta(days=900),
                places=[{"name": "Generated Hall", "town": "Generated Town"}])
    await plan(engine, unit, "told", **at_time(NOW - timedelta(hours=3)))
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit, "intention_due", f"{unit}:told", NOW - timedelta(hours=3), "graph_clock",
            occurrence=(NOW - timedelta(hours=3)).isoformat()))
        await conn.execute(sa.insert(REGISTRY).values(id=f"{unit}:item", unit=unit, kind="item"))
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit, "new_item", f"{unit}:item", NOW - timedelta(minutes=5), "fixture"))
        await conn.execute(sa.insert(MUSIC_WORK).values(
            kind="drop", subject=f"{unit}:song", unit=unit))
        await conn.execute(sa.insert(HEAD).values(
            person_id=PERSON, source="generated", account_key=f"{unit}:account", units=[unit],
            observed_at=LEFT, visibility="observed", availability="online", activities=[],
            sessions=[asdict(Session("playing", "Game", "generated", 1, 2, settled=True))]))


async def _work(engine, policy):
    """One look of each of them."""
    assert await graph_observe(
        engine, lambda: NOW, Metrics(), room_slots=FakeRoomSlots({})).tick()
    access = IdentityAccess.for_files(Persons({}, {}), policy)
    wakes = wire.wake_claims(engine, access, LineagePolicy.from_policy(policy, access=access))
    groups, unplaced = await wakes.groups(NOW, POLICY)
    assert (groups, unplaced) == ((WakeGroup(ON, None),), 0)
    for group in groups:
        assert await wakes.claim(group, NOW, POLICY)
    due = SqlProactiveClaims(engine)
    told = await due.due_intentions(NOW)
    assert {one.unit for one in told} == {ON}
    assert await due.claim(told[0], NOW)
    assert {one.unit for one in await wire.SqlClaimsToRevise(engine).to_revise(100)} == {ON}
    assert [one.unit for one in await wire.SqlPlansToPlace(engine).to_place(9)] == [ON]
    music = SqlMusicStore(engine)
    assert [work and work.unit for work in (
        await music.claim("a", 60), await music.claim("b", 60))] == [ON, None]
    registration = engine.get_execution_options()["item_registration"]
    await SqlActivityStore(engine, registration).retire_unlinked("generated", set())
    assert await SqlSocialStreamStore(engine, registration=registration).record_counts(
        network="instagram", items=[_post(8)], read_id=None) == 1
    assert await SqlSourceHealthLog(engine).record(
        source="presence", scope="generated-circle", event="poll", outcome="error",
        at_ms=int(NOW.timestamp() * 1000))


def _post(likes):
    return SocialItem(
        network="instagram", item_id="generated-post", kind="post", account="generated",
        taken_at=LEFT, expires_at=None, caption=None, alt_text=None, media=(),
        counts=ItemCounts(likes=likes, comments=1))


async def test_nothing_that_works_by_stored_rows_writes_for_a_unit_that_is_off(engine):
    named(engine, OFF, ON)
    for unit in (OFF, ON):
        await _seed(engine, unit)
    registration = engine.get_execution_options()["item_registration"]

    async def both(person):
        return OFF, ON

    registration.scope.person_units = both
    store = SqlSocialStreamStore(engine, registration=registration)
    await store.insert_item(_post(7), person=PERSON, seen_at=LEFT, origin="poll")
    async with engine.begin() as conn:
        await SqlSourceHealthLog(engine).record_in(
            conn, source="presence", scope="generated-circle", event="poll", outcome="ok",
            at_ms=int(LEFT.timestamp() * 1000), units=(OFF, ON))

    policy = named(engine, ON)
    before, beside = await rows_of(engine, OFF), await rows_of(engine, ON)
    await _work(engine, policy)

    # What an account is doing now is no longer watched, so that one row goes, as for any account.
    after = await rows_of(engine, OFF)
    assert after == before | {"activity_head": []}
    worked = await rows_of(engine, ON)
    for table in ("graph_stimulus", "graph_stimulus_claim", "intention_verdict", "activity_event",
                  "social_item_count", "source_health"):
        assert len(worked[table]) > len(beside[table]), table


async def _states(engine):
    async with engine.connect() as conn:
        return {row.id.partition(":")[2]: (row.state, row.ending) for row in await conn.execute(
            sa.select(INTENTION.c.id, INTENTION.c.state, INTENTION.c.ending))}


async def _seen(engine):
    """What a pass of her own or a reflection would now find to do."""
    async with engine.connect() as conn:
        claimed = METADATA.tables["graph_stimulus_claim"].c
        s = GRAPH_STIMULUS.c
        return sorted((await conn.execute(sa.select(s.kind, s.graph_id, s.occurrence).where(
            ~sa.exists().where(claimed.graph_id == s.graph_id, claimed.kind == s.kind,
                               claimed.occurrence == s.occurrence, claimed.state == "closed"),
        ))).tuples())


async def test_put_back_a_plan_whose_time_passed_ends_silently_and_the_others_go_on(engine):
    named(engine, OFF)
    away = LEFT + timedelta(days=2)
    await plan(engine, OFF, "once", **at_time(away))
    await plan(engine, OFF, "daily", **at_time(LEFT + timedelta(hours=1), every="daily", count=40))
    await plan(engine, OFF, "to-come", **at_time(NOW + timedelta(days=2)))
    await plan(engine, OFF, "ended", deadline=away)
    await plan(engine, OFF, "given-up", drop_when_form="deadline",
               drop_when={"at": away.isoformat()})
    await plan(engine, OFF, "cease", form="maintain", done_when_form=None,
               done_when=sa.null(), holds_while_form="act_event", holds_while={"act": "fixture"},
               **at_time(away))
    await plan(engine, OFF, "open")
    for at, units in ((LEFT - timedelta(days=5), (OFF, ON)), (LEFT, (ON,)), (BACK, (OFF, ON)),
                      (NOW - timedelta(minutes=9), (ON, OFF))):
        await loaded(engine, at, *units)

    named(engine, OFF, ON)
    observe = graph_observe(engine, lambda: NOW, Metrics(), room_slots=FakeRoomSlots({}))
    assert await observe.settle_back()
    assert await _seen(engine) == []
    before = await rows_of(engine, OFF)
    assert await graph_observe(
        engine, lambda: NOW, Metrics(), room_slots=FakeRoomSlots({})).settle_back()
    assert await rows_of(engine, OFF) == before, "a later start settles nothing again"
    assert await observe.tick()

    assert await _states(engine) == {
        "once": ("ended", "unknown"), "ended": ("ended", "unknown"),
        "given-up": ("ended", "dropped"), "cease": ("ended", "dropped"),
        "daily": ("open", None), "to-come": ("open", None), "open": ("open", None)}
    assert await _seen(engine) == []
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(INTENTION_VERDICT)) == 3

    later = NOW + timedelta(days=1)
    assert await graph_observe(
        engine, lambda: later, Metrics(), room_slots=FakeRoomSlots({})).tick()
    [(kind, id_, occurrence)] = await _seen(engine)
    assert (kind, id_) == ("intention_due", f"{OFF}:daily")
    assert BACK < datetime.fromisoformat(occurrence) <= later


async def test_after_nora_was_stopped_and_no_unit_was_off_what_came_due_is_caught_up(engine):
    named(engine, ON)
    await plan(engine, ON, "once", **at_time(LEFT + timedelta(days=2)))
    await loaded(engine, LEFT, ON)
    await loaded(engine, BACK, ON)
    observe = graph_observe(engine, lambda: NOW, Metrics(), room_slots=FakeRoomSlots({}))
    assert await observe.tick()
    assert [kind for kind, *_ in await _seen(engine)] == ["intention_due"]


async def test_a_unit_waits_until_what_came_due_while_it_was_off_is_settled(engine):
    named(engine, OFF)
    await plan(engine, OFF, "once", **at_time(LEFT + timedelta(days=2)))
    await loaded(engine, LEFT, ON)
    await loaded(engine, BACK, OFF)
    metrics = Metrics()
    observe = graph_observe(engine, lambda: NOW, metrics, room_slots=FakeRoomSlots({}))
    since = observe._since

    async def away():
        raise RuntimeError("generated outage")

    observe._since = away
    assert not await observe.tick()
    assert metrics.get("nora_errors_total", stage="put_back") == 1
    assert await _seen(engine) == [] and await _states(engine) == {"once": ("open", None)}
    observe._since = since
    assert await observe.tick()
    assert await _states(engine) == {"once": ("ended", "unknown")}


async def test_since_when_a_unit_is_on_again_is_read_from_the_files_nora_started_with(engine):
    store = SqlRevisionStore(engine)
    assert await store.units_since() == {}
    times = [LEFT + timedelta(days=day) for day in range(6)]
    for at, units in zip(times, ((ON, OFF), (ON,), (ON, OFF), (ON,), (ON, OFF), (ON, OFF)),
                         strict=True):
        await loaded(engine, at, *units)
    await store.record_config(file="policy.toml", path="/generated", loaded_at=NOW,
                              hostname="generated", content="not a policy [")
    await store.record_config(file="config.toml", path="/generated", loaded_at=NOW,
                              hostname="generated", content="")
    assert await store.units_since() == {OFF: times[4]}


async def test_a_unit_that_is_off_is_told_of_nowhere_and_what_it_used_stays_in_the_sums(engine):
    policy = named(engine, ON)
    record = SqlUsage(engine)
    await record.add_calls([
        CallRow(replace(CALL, at=NOW - timedelta(hours=2), outcome="failed"), unit,
                f"pass-{unit}", "called")
        for unit in (ON, OFF)])
    reads = UsageReads(record, "UTC", str, policy.named_units, clock=lambda: NOW)

    by_unit = await reads.usage(UsageQuery(days=14, grouping="unit"))
    assert {item.value: item.calls for item in by_unit.items} == {ON: 1, None: 1}
    by_model = await reads.usage(UsageQuery(days=14, grouping="model"))
    assert sum(item.calls for item in by_model.items) == 2
    assert (await reads.usage(UsageQuery(days=14, grouping="day", unit=OFF))).items == ()
    assert [one.unit for one in (await reads.passes(PassesQuery(), None, 20)).items] == [ON]
    assert (await reads.passes(PassesQuery(unit=OFF), None, 20)).items == ()
    assert await reads.one(f"pass-{ON}") and await reads.one(f"pass-{OFF}") is None
    [counts] = (await reads.counts(14)).items
    assert [one.unit for one in counts.units] == [ON]

    # Everything else a person is shown goes by the scopes and by the units they are in.
    scopes = await FileTopologySource(policy).scopes()
    assert not [scope for scope in scopes if OFF in scope.id]
    access = IdentityAccess.for_files(Persons({}, {}), policy)
    assert await access.member_units(PERSON) == (ON,)

