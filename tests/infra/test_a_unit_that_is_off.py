"""A unit the policy no longer names: nothing works on it, nobody is shown it, and put back it goes
on with what it had, without a word on what came due meanwhile."""

import hashlib
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.app.graph_observe import graph_observe
from nora.app.usage_api import PassesQuery, UsageQuery, UsageReads
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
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
from nora.infra.sql.item_registration import (
    PolicyNotGivenError,
    RegistrationScope,
    SqlItemRegistration,
    serve_every_unit,
    units_on,
)
from nora.infra.sql.owed_readings import SqlOwedReadings
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.schema import (
    MEDIA_OBJECTS,
    MESSAGES,
    METADATA,
    SOCIAL_ITEM,
    SOCIAL_ITEM_STATE,
)
from nora.infra.sql.schema_group_music import MUSIC_WORK
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.infra.sql.usage import CallRow, SqlUsage
from nora.memory import WakeClosed, wire
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.put_back import SqlPutBack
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
    max_concurrent_sessions=3, backoff_max_seconds=0, zone=UTC)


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
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=_picture(unit), media_type="image/png", size=1, source="room", title="",
            description="", created_at_ms=0, provenance=_owed(unit)))
        await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id=f"room-{unit}", conversation_type="group",
            sender_id="generated-account", ts=1, body="Generated words.", unit=unit,
            graph_id=f"{unit}:item", origin_room=f"signal:room-{unit}", occurred_at=LEFT,
            asserted_at=LEFT, valid_from=LEFT))
        await conn.execute(sa.insert(HEAD).values(
            person_id=PERSON, source="generated", account_key=f"{unit}:account", units=[unit],
            observed_at=LEFT, visibility="observed", availability="online", activities=[],
            sessions=[asdict(Session("playing", "Game", "generated", 1, 2, settled=True))]))


def _owed(unit):
    return {"reading": {
        "state": "owed", "label": "image", "platform": "signal", "unit": unit,
        "conversation_id": f"room-{unit}", "since_ms": 0, "due_ms": 0}}


def _picture(unit):
    return hashlib.sha256(unit.encode()).hexdigest()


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
    store = SqlSocialStreamStore(engine, registration=registration)
    await store.record_place(network="instagram", item_id="generated-post", place="New Pier")
    assert [one.item_id for one in await store.unperceived(since=LEFT, limit=9)] == [
        "generated-post"]
    await store.record_perception(
        network="instagram", item_id="generated-post", person=PERSON, units=(ON,), origin="poll",
        outcome="ok", calls=1, at=NOW)
    owed = await SqlOwedReadings(engine).due_readings(now_ms=1, limit=9)
    assert {one.unit for one in owed} == {ON, None}, "what is of no unit is read all the same"
    assert [row.unit for row in await SqlRecordStore(engine).unattributed(limit=9)] == [ON]
    assert await SqlSourceHealthLog(engine).record(
        source="presence", scope="generated-circle", event="poll", outcome="error",
        at_ms=int(NOW.timestamp() * 1000))


def _post(likes, item_id="generated-post"):
    return SocialItem(
        network="instagram", item_id=item_id, kind="post", account="generated",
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
    await store.insert_item(_post(7), person=PERSON, seen_at=LEFT, origin="poll",
                            media_ref=_picture(ON), location="Old Pier")

    async def only_off(person):
        return (OFF,)

    async with engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=_picture("direct"), media_type="image/png", size=1, source="room", title="",
            description="", created_at_ms=0, provenance=_owed(None)))
    registration.scope.person_units = only_off
    await store.insert_item(_post(7, "post-of-the-other"), person=PERSON, seen_at=LEFT,
                            origin="poll", media_ref=_picture(OFF))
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
                  "social_item_count", "social_item_state", "source_health"):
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
    assert await SqlPutBack(engine).units_ready(NOW) == {OFF, ON}
    assert await _seen(engine) == []
    before = await rows_of(engine, OFF)
    assert await SqlPutBack(engine).units_ready(NOW) == {OFF, ON}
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


async def test_a_unit_waits_until_what_came_due_while_it_was_off_is_settled(
    engine, monkeypatch,
):
    named(engine, OFF)
    await plan(engine, OFF, "once", **at_time(LEFT + timedelta(days=2)))
    await loaded(engine, LEFT, ON)
    await loaded(engine, BACK, OFF)
    metrics = Metrics()
    observe = graph_observe(engine, lambda: NOW, metrics, room_slots=FakeRoomSlots({}))
    with monkeypatch.context() as down:
        async def away(_store):
            raise RuntimeError("generated outage")

        down.setattr(SqlRevisionStore, "units_since", away)
        assert not await observe.tick()
    assert metrics.get("nora_errors_total", stage="put_back") == 1
    assert await _seen(engine) == [] and await _states(engine) == {"once": ("open", None)}
    assert await observe.tick()
    assert await _states(engine) == {"once": ("ended", "unknown")}


async def test_a_unit_that_cannot_be_settled_holds_up_no_other(engine, monkeypatch):
    first, never_off = f"a-{OFF}", f"z-{ON}"
    named(engine, first, never_off)
    for unit in (first, never_off):
        await plan(engine, unit, "due", **at_time(BACK - timedelta(hours=1)))
        await _published(engine, unit, "due", BACK - timedelta(hours=1))
    await loaded(engine, LEFT, never_off)
    await loaded(engine, BACK, first, never_off)
    settle = SqlPutBack.settle

    async def fails(self, unit, *rest):
        if unit == first:
            raise RuntimeError("generated outage")
        await settle(self, unit, *rest)

    monkeypatch.setattr(SqlPutBack, "settle", fails)
    metrics, due = Metrics(), SqlProactiveClaims(engine)
    await plan(engine, never_off, "later", **at_time(NOW - timedelta(minutes=3)))
    assert not await graph_observe(
        engine, lambda: NOW, metrics, room_slots=FakeRoomSlots({})).tick()
    assert metrics.get("nora_errors_total", stage="put_back") == 1
    assert ("intention_due", f"{never_off}:later") in [seen[:2] for seen in await _seen(engine)]
    assert {one.unit for one in await due.due_intentions(NOW)} == {never_off}

    monkeypatch.setattr(SqlPutBack, "settle", settle)
    assert {one.unit for one in await due.due_intentions(NOW)} == {never_off}
    assert await _units_states(engine, "due") == {first: "ended", never_off: "open"}


async def test_a_unit_off_and_on_between_two_looks_brings_up_nothing_old(engine):
    """Only the record of the files tells, each time anew: no look ever found it gone."""
    named(engine, OFF, ON)
    await loaded(engine, LEFT, OFF, ON)
    now = BACK
    observe = graph_observe(engine, lambda: now, Metrics(), room_slots=FakeRoomSlots({}))
    due = SqlProactiveClaims(engine)
    assert await observe.tick()
    assert await due.due_intentions(now) == ()
    for name in ("once", "once-more"):
        came_due = now + timedelta(seconds=20)
        await plan(engine, OFF, name, **at_time(came_due))
        await loaded(engine, came_due - timedelta(seconds=5), ON)
        await loaded(engine, came_due + timedelta(seconds=5), OFF, ON)
        now += timedelta(minutes=1)
        assert await observe.tick()
        assert await _seen(engine) == []
        assert await due.due_intentions(now) == ()
        assert (await _states(engine))[name] == ("ended", "unknown")


async def test_a_replay_from_before_the_return_keeps_the_plans_that_are_still_ahead(engine):
    """The clock of a replay stands before the record: nothing was missed at that time."""
    named(engine, OFF, ON)
    then = LEFT - timedelta(days=1)
    await plan(engine, OFF, "ahead", **at_time(LEFT - timedelta(minutes=1)))
    await loaded(engine, LEFT, ON)
    await loaded(engine, BACK, OFF, ON)
    due = SqlProactiveClaims(engine)
    assert await due.due_intentions(then) == ()
    assert (await _states(engine))["ahead"][0] == "open"
    assert await due.due_intentions(NOW) == ()
    assert (await _states(engine))["ahead"] == ("ended", "unknown")


@pytest.mark.parametrize("poller", ["reminders", "reflection"])
async def test_whatever_looks_first_after_the_return_finds_nothing_old(engine, poller):
    """A reminder already published before the unit went off, and no look of the clock yet."""
    policy = named(engine, OFF, ON)
    at = LEFT - timedelta(minutes=1)
    for unit in (OFF, ON):
        await plan(engine, unit, "told", **at_time(at))
        await _published(engine, unit, "told", at)
    await loaded(engine, LEFT, ON)
    await loaded(engine, BACK, OFF, ON)
    if poller == "reminders":
        due = SqlProactiveClaims(engine)
        assert {one.unit for one in await due.due_intentions(NOW)} == {ON}
    else:
        access = IdentityAccess.for_files(Persons({}, {}), policy)
        await wire.wake_claims(engine, access, LineagePolicy.from_policy(
            policy, access=access)).groups(NOW, POLICY)
    assert await _units_states(engine, "told") == {OFF: "ended", ON: "open"}


async def test_what_was_found_due_is_not_begun_once_the_unit_is_off(engine):
    policy = named(engine, OFF, ON)
    await _seed(engine, OFF)
    access = IdentityAccess.for_files(Persons({}, {}), policy)
    wakes = wire.wake_claims(engine, access, LineagePolicy.from_policy(policy, access=access))
    reminders = SqlProactiveClaims(engine)
    [due], ([group], _) = await reminders.due_intentions(NOW), await wakes.groups(NOW, POLICY)
    named(engine, ON)
    before = await rows_of(engine, OFF)
    assert await reminders.claim(due, NOW) is None
    assert await wakes.claim(group, NOW, POLICY) is None
    assert await rows_of(engine, OFF) == before


@pytest.mark.parametrize("waits", ["recovery", "hold"])
async def test_a_unit_put_back_while_a_look_waits_is_settled_at_once(engine, waits):
    """What one look of the poller waits for can last longer than the unit is off."""
    policy, now = named(engine, OFF, ON), NOW
    await _seed(engine, OFF)
    await loaded(engine, LEFT, OFF, ON)
    await plan(engine, OFF, "missed", **at_time(NOW + timedelta(seconds=10)))

    async def off_and_on(at):
        nonlocal now
        if at == waits:
            await loaded(engine, NOW + timedelta(seconds=5), ON)
            await loaded(engine, NOW + timedelta(seconds=15), OFF, ON)
            now = NOW + timedelta(seconds=20)

    class Holds(SqlRoomHolds):
        async def take(self, *asked, **more):
            await off_and_on("hold")
            return await super().take(*asked, **more)

    class Pass:
        async def run(self, claim):
            return WakeClosed()

    class Store:
        def __init__(self, store):
            self._store = store

        def __getattr__(self, name):
            return getattr(self._store, name)

        async def recover(self, *asked):
            await self._store.recover(*asked)
            await off_and_on("recovery")

    access = IdentityAccess.for_files(Persons({}, {}), policy)
    poller = WakePoller(
        wire.wake_claims(engine, access, LineagePolicy.from_policy(policy, access=access)),
        Pass(), Metrics(), lambda: now, config=CognitionConfig(),
        holds=Holds(engine, work=True))
    poller.wrap_store(Store)
    await poller.poll()
    assert now > NOW and (await _states(engine))["missed"] == ("ended", "unknown")
    await poller.drain()


async def _units_states(engine, name):
    i = INTENTION.c
    async with engine.connect() as conn:
        return dict((await conn.execute(sa.select(i.unit, i.state).where(
            i.id == i.unit + f":{name}"))).tuples().all())


async def _published(engine, unit, name, at):
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit, "intention_due", f"{unit}:{name}", at, "graph_clock", occurrence=at.isoformat()))


async def test_what_is_taken_back_reaches_a_unit_that_is_off_and_a_change_follows_it_back(engine):
    named(engine, OFF, ON)
    registration = engine.get_execution_options()["item_registration"]

    async def both(person):
        return OFF, ON

    registration.scope.person_units = both
    store = SqlSocialStreamStore(engine, registration=registration)
    for item_id in ("moved", "place-removed", "gone"):
        await store.insert_item(_post(1, item_id), person=PERSON, seen_at=LEFT, origin="poll",
                                location="Old Pier")
    named(engine, ON)
    away = SqlSocialStreamStore(
        engine, registration=engine.get_execution_options()["item_registration"])
    await away.record_place(network="instagram", item_id="moved", place="New Pier")
    await away.record_place(network="instagram", item_id="place-removed", place=None)
    await away.record_state(network="instagram", item_id="gone", state="gone")
    ids = ["moved", "place-removed"]
    assert await away.current_places(network="instagram", item_ids=ids) == {
        "moved": {"New Pier"}, "place-removed": {None}}, "else every read would write it again"
    s = SOCIAL_ITEM_STATE.c
    async with engine.connect() as conn:
        assert sorted(await conn.scalars(sa.select(s.item_id).where(s.unit == OFF))) == [
            "gone", "place-removed"]
        assert await conn.scalar(sa.select(sa.func.count()).select_from(SOCIAL_ITEM).where(
            SOCIAL_ITEM.c.unit == OFF)) == 3
    assert await store.current_places(network="instagram", item_ids=ids) == {
        "moved": {"Old Pier", "New Pier"}, "place-removed": {None}}, "the next read tells it"


async def test_an_engine_that_was_given_no_policy_says_so_and_takes_no_unit_for_on(engine):
    with pytest.raises(PolicyNotGivenError):
        units_on(engine)
    with pytest.raises(PolicyNotGivenError):
        await SqlOwedReadings(engine).due_readings(now_ms=1, limit=9)
    assert units_on(serve_every_unit(engine)) is None
    named(engine, ON)
    assert units_on(engine) == {ON}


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

