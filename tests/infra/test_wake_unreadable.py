"""A wake closes what its reading scope will never see, gives back what is refused only for now,
and spends no attempt on an outage of the access it reads by."""

import logging
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.wake_poller import WakePoller, wake_policy
from nora.app.wake_rooms import WakeRoomSlots
from nora.config import CognitionConfig
from nora.domain.access_contract import Action
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import (
    PLAY,
    PORTAL,
    ROW,
    SOCIAL,
    UNRESOLVED,
    Lineage,
    LineageEntry,
    LineageSnapshot,
    LiveRoom,
    message,
    room_key,
)
from nora.domain.managed import ManagedPerson, PersonLifecycle, room_scope_id
from nora.domain.resource_registry import unit_address
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import MESSAGES
from nora.memory import WakeClaim, WakeClosed, WakeFailed, WakeInput, wire
from nora.memory.domain.pass_declarations import declaration
from nora.obs.metrics import Metrics
from nora.people.app.managed import ManagedServices
from nora.platform.discord.channels import StaticChannelDirectory
from nora.policy import Conversation, Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_pass_anchors import SCOPE, pointers, reader
from tests.infra.test_proactive_claims import DUE, claim_rows
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, ORIGIN, claim_store
from tests.infra.test_wake_gatherings import _taken_back_stay
from tests.infra.test_wake_pass import tick
from tests.infra.test_wake_runner import WakeModel, _block, _stored_message, observation, runner
from tests.unit.test_portal_room import allow, grant

_CLOSED_ELSEWHERE = {
    "words in a direct room": ({}, {"room": DM, "dm": True, "person": OTHER}),
    "words in a room the unit left": ({}, {"room": "left-room"}),
    "a player outside the audience": ({"lineage": (PLAY, "former-member")}, {}),
    "an author who opted out": ({"lineage": (SOCIAL, OTHER)}, {}),
    "a source nobody can name": ({"lineage": (UNRESOLVED,)}, {}),
}


async def _dropped(scenario, name, plan, words):
    """An intention of the shared room, dropped on `words`."""
    if entry := plan.get("lineage"):
        plan = {"lineage": Lineage.of({ROW: (LineageEntry(*entry),)}).to_json()}
    await intention(
        scenario, name, origin_room=ORIGIN, content=f"Generated plan {name}.",
        delivery_mode="choose_moment",
        trigger={"kind": "time", "at": DUE.isoformat(), "zone": "UTC"}, **plan,
    )
    witness = f"words-{name}"
    await scenario.item(witness, "Generated: never mind.", **words)
    async with scenario.engine.begin() as conn:
        row = (await conn.execute(sa.select(INTENTION).where(
            INTENTION.c.id == name))).mappings().one()
        said = (await conn.execute(sa.select(MESSAGES).where(
            MESSAGES.c.graph_id == witness))).mappings().one()
        await scenario.graph.end_intention_in(
            conn, row, "dropped", witness_id=witness, witness_at=AT, witness_scope=said,
            witness_source="messages",
        )


async def _verify(scenario, now):
    await wire.intention_verifier(
        scenario.engine, lambda: now, max_poll_gap_seconds=900,
        room_slots=WakeRoomSlots(scenario.policy, slots(scenario)),
    ).run_once()


def _poller(scenario, model, metrics, now, *, access=None, **config):
    """A live poller; `now` is an instant, or a list whose first entry is the time."""
    clock = (lambda: now[0]) if isinstance(now, list) else (lambda: now)
    return WakePoller(
        claim_store(scenario, access=access, metrics=metrics),
        runner(scenario, model, access=access), metrics, clock,
        config=CognitionConfig(
            **{"quiet_seconds": 1, "cooldown_seconds": 0, "batch_min": 1, **config}),
    )


async def _claimed(scenario):
    [row] = await claim_rows(scenario)
    return row["state"], row["attempts"], row["close_reason"]


@pytest.mark.parametrize("cause", _CLOSED_ELSEWHERE)
async def test_a_dropped_verdict_the_unit_may_not_read_closes_with_its_reason(
    scenario, cause, caplog,
):
    await pointers(scenario)
    scenario.persons = replace(scenario.persons, _social_off=frozenset({OTHER}))
    await _dropped(scenario, "ordinary", {}, {})
    for name in ("elsewhere-1", "elsewhere-2"):
        await _dropped(scenario, name, *_CLOSED_ELSEWHERE[cause])
    # Unrelated to the verdicts: it makes the same read partial.
    await scenario.claim("walk-belief", content={"text": "Generated walking habit"})
    await write_edge(scenario, "walk-belief", "person-here", "about")
    await write_edge(scenario, "walk-belief", await _taken_back_stay(scenario), "cites")
    now = await scenario.now()
    await _verify(scenario, now)
    verdicts = {s.graph_id: s.room for s in await SqlGraphStimuli(scenario.engine).read(UNIT)}
    assert list(verdicts.values()) == [ORIGIN] * 3
    model, metrics = WakeModel([]), Metrics()
    poller = _poller(scenario, model, metrics, now + timedelta(seconds=5))

    with caplog.at_level(logging.WARNING, logger="nora.app.wake_pass"):
        await tick(poller)
        await tick(poller)

    assert [record.getMessage() for record in caplog.records] == [
        "Wake agenda closed as outside its scope 2 of 3 claimed stimuli "
        "(verify:verdict, verify:verdict; read partial)",
    ]
    rows = await claim_rows(scenario)
    assert sorted((r["state"], r["attempts"], r["close_reason"] or "") for r in rows) == [
        ("closed", 0, ""), *[("closed", 0, "outside_reading_scope")] * 2,
    ]
    assert metrics.get("nora_wake_stimulus_unreadable_total") == 2
    assert len(model.seen) == 1
    prompt = model.prompt()
    assert "Generated plan ordinary." in _block(prompt, "outcomes_and_corrections")
    assert "elsewhere" not in prompt


async def test_a_wake_of_only_unreadable_input_runs_no_model_and_spends_no_rule(scenario):
    await pointers(scenario)
    await _dropped(scenario, "elsewhere", *_CLOSED_ELSEWHERE["words in a direct room"])
    now = await scenario.now()
    await _verify(scenario, now)
    model = WakeModel([])
    await tick(_poller(scenario, model, Metrics(), now + timedelta(seconds=5)))
    [row] = await claim_rows(scenario)
    assert (row["state"], row["close_reason"], row["trigger_rule"]) == (
        "closed", "outside_reading_scope", None)
    assert model.seen == []


async def test_a_deed_is_shown_without_the_record_its_wake_may_not_read(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "deed-row", "Generated deed.", at=AT)
    await _stored_message(scenario, "readable", "Generated part.", at=AT)
    await scenario.item("private-part", "Generated private part.", room=DM, dm=True, person=OTHER)
    deed = replace(observation("deed-row"), kind="leftovers",
                   dependents=("readable", "private-part"))
    model = WakeModel([])
    wake = WakeClaim(GROUP, (deed,), await scenario.now(), "wake-deed")
    assert await runner(scenario, model).run(wake) == WakeClosed()
    changes = _block(model.prompt(), "changes")
    assert "Generated deed." in changes and "Generated part." in changes
    assert 'records_withheld="1"' in changes
    assert "private-part" not in model.prompt() and "private part" not in model.prompt()


@pytest.mark.parametrize("child", ["revised", "hidden"])
async def test_an_ended_parent_is_shown_with_the_child_as_it_stands_or_not_at_all(scenario, child):
    await pointers(scenario)
    await intention(scenario, "parent", content="Generated parent.", state="ended",
                    ending="dropped", ended_at=AT)
    await intention(scenario, "child", content="Generated first wording.",
                    state="superseded" if child == "revised" else "open",
                    exposure="operator" if child == "hidden" else "internal")
    if child == "revised":
        await intention(scenario, "child-2", content="Generated new wording.", replaces="child")
    asked = GraphStimulus(UNIT, "dependency", "parent", AT, "verify", ROOM, PERSON,
                          dependents=("child",), occurrence="children:child")
    model = WakeModel([])
    wake = WakeClaim(GROUP, (asked,), await scenario.now(), "wake-parent")
    outcome = await runner(scenario, model).run(wake)
    if child == "hidden":
        assert outcome == WakeClosed(unreadable=(asked,)) and model.seen == []
    else:
        assert outcome == WakeClosed()
        assert "Generated new wording." in _block(model.prompt(), "changes")


@pytest.mark.parametrize(("live", "unreadable"), [
    (LiveRoom(frozenset({PERSON})), {"said-elsewhere"}),
    (LiveRoom(frozenset({PERSON}), unnamed=1), set()),
    (LiveRoom(frozenset({PERSON}), degraded=True), set()),
    (LiveRoom(frozenset(), available=False), set()),
])
async def test_an_uncertain_roster_never_decides_that_a_row_is_unreadable(
    scenario, live, unreadable,
):
    await pointers(scenario)
    there = Lineage.of({ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json()
    await scenario.claim("said-elsewhere", lineage=there)
    scope = replace(SCOPE, room=replace(SCOPE.room, live=live))
    seeds = await reader(scenario).build(
        declaration("wake"), WakeInput((replace(observation("said-elsewhere"), kind="valid_to"),)),
        scope, await scenario.now(),
    )
    assert (seeds.cause, seeds.unreadable) == (None, unreadable)


class _ManagedOutage(IdentityAccess):
    """File identities whose answer about a room's members can stop, as a managed one's."""

    down = True

    @property
    def is_file_backend(self) -> bool:
        return False

    async def lineage_snapshot(self, scopes):
        both = frozenset({PERSON, OTHER})
        members = {scope.id: None if self.down else both for scope in scopes}
        present = {scope.id: frozenset() if self.down else both for scope in scopes}
        assert room_scope_id("signal", ROOM) in members
        return LineageSnapshot(members, present, (), {}, unknown=self.down)


async def test_a_unit_wake_gives_back_what_it_refuses_while_members_are_unknown(scenario):
    await pointers(scenario)
    await _dropped(scenario, "played", {"lineage": (PLAY, PERSON)}, {})
    now = await scenario.now()
    await _verify(scenario, now)
    access = _ManagedOutage(file_persons=scenario.persons, file_policy=scenario.policy)
    model, clock = WakeModel([]), [now + timedelta(seconds=5)]
    poller = _poller(scenario, model, Metrics(), clock, access=access)
    for _ in range(4):
        await tick(poller)
        assert await _claimed(scenario) == ("released", 0, None)
        clock[0] += timedelta(hours=7)
    assert model.seen == []
    access.down = False
    await tick(poller)
    assert await _claimed(scenario) == ("closed", 0, None)
    assert "Generated plan played." in model.prompt()


async def test_an_input_left_out_beside_others_spends_no_attempt_while_members_are_unknown(
    scenario,
):
    await pointers(scenario)
    await _dropped(scenario, "played", {"lineage": (PLAY, PERSON)}, {})
    await _dropped(scenario, "ordinary", {}, {})
    now = await scenario.now()
    await _verify(scenario, now)
    access = _ManagedOutage(file_persons=scenario.persons, file_policy=scenario.policy)
    await tick(_poller(scenario, WakeModel([]), Metrics(), now + timedelta(seconds=5),
                       access=access))
    assert sorted((r["state"], r["attempts"], r["deferred"])
                  for r in await claim_rows(scenario)) == [("closed", 0, 0), ("released", 0, 1)]


_GUILD = "100000000000000001"


@pytest.mark.parametrize(("plan", "words"), [
    ({}, {"origin_room": f"discord:{_GUILD}/one"}),  # said in the channel itself
    ({"lineage": (PLAY, "server-member")}, {}),  # known to the unit only through that channel
], ids=["said there", "a player from there"])
@pytest.mark.parametrize("names", [
    {"one": " "}, {"one": "Generated lounge", "two": "Generated lounge"},
], ids=["blank", "shared"])
async def test_a_unit_wake_gives_back_what_rests_on_a_channel_only_while_it_has_no_name(
    scenario, plan, words, names,
):
    names = dict(names)
    space = Conversation("discord", frozenset(), frozenset({"server-member", PERSON}),
                         unit=UNIT, guild=_GUILD)
    rooms = scenario.policy.rooms()
    scenario.policy = Policy(
        (*rooms, space), _by_id={(r.platform, r.primary_id): r for r in rooms},
        _by_guild={("discord", _GUILD): space},
        _channels=StaticChannelDirectory({_GUILD: names}),
    )
    await pointers(scenario)
    await _dropped(scenario, "in-channel", plan, words)
    now = await scenario.now()
    await _verify(scenario, now)
    model, clock = WakeModel([]), [now + timedelta(seconds=5)]
    poller = _poller(scenario, model, Metrics(), clock)
    tries = 0
    if len(names) == 1:
        await tick(poller)
        assert await _claimed(scenario) == ("released", 1, None) and model.seen == []
        tries, names["one"] = 1, "Generated lounge"
        clock[0] += timedelta(hours=7)

    await tick(poller)
    assert await _claimed(scenario) == ("closed", tries, None)
    assert "Generated plan in-channel." in model.prompt()


@pytest.mark.parametrize("hidden", [("old",), ("old", "between")])
async def test_a_stimulus_naming_a_refused_revision_is_judged_at_the_current_one(scenario, hidden):
    await pointers(scenario)
    rows = ("old", "between", "current")
    for index, row in enumerate(rows):
        await intention(
            scenario, row, content=f"Generated {row} wording.",
            state="open" if row == "current" else "superseded",
            exposure="operator" if row in hidden else "internal",
            replaces=rows[index - 1] if index else None)
    changed = replace(observation("old"), kind="dependency", source="intention")
    model = WakeModel([])
    wake = WakeClaim(GROUP, (changed,), await scenario.now(), "wake-revised")
    assert await runner(scenario, model).run(wake) == WakeClosed()
    changes = _block(model.prompt(), "changes")
    assert "Generated current wording." in changes and "Generated old" not in model.prompt()


async def test_a_row_the_replay_clock_withholds_is_not_refused(scenario):
    await pointers(scenario)
    await _stored_message(scenario, "later", "Generated later words.", at=AT)
    seeds = await reader(scenario).build(
        declaration("wake"), WakeInput((observation("later"),)), SCOPE, AT,
        ceiling=AT - timedelta(hours=1))
    assert (seeds.cause, seeds.unreadable) == (None, frozenset())


async def _managed(scenario):
    """The scenario's people and rooms held by the identity service; `OTHER` is allowed `direct`."""
    services = ManagedServices(
        FakeBindingStore(), FakeStatementRecord(), FakeGrantStore(),
        FakeTopologySource(
            rooms={room_scope_id(r.platform, r.primary_id): (UNIT, False)
                   for r in scenario.policy.rooms()},
            units={UNIT}, primary_unit=UNIT),
        FakeIdentityRegistry(), FakeLinkRequests(),
    )
    for person in (PERSON, OTHER):
        services.bindings.people[person] = ManagedPerson(
            person, PersonLifecycle.ACTIVE, display_name="Generated name")
    await grant(services, allow(OTHER, Action.DIRECT, unit_address(UNIT)))
    return services


@pytest.mark.parametrize("cause", ["the permission service is down", "the holder is on hold"])
async def test_an_outage_of_access_parks_nothing_and_its_input_is_reflected_on_once(
    scenario, cause,
):
    """Rights stay unread over more tries than park an input, then can be read again."""
    rooms = scenario.policy.rooms()
    scenario.policy = Policy(rooms, dm_persons=frozenset({OTHER}), _primary=UNIT,
                             _by_id={(r.platform, r.primary_id): r for r in rooms})
    portal = room_key(PORTAL, OTHER)
    now = await scenario.now()
    await scenario.item("said-in-private", "Generated private words.", room=OTHER, dm=True,
                        person=OTHER, origin_room=portal, direct_owner=OTHER)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).values(platform=PORTAL))
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "said-in-private", now, "messages", portal, OTHER))
    services = await _managed(scenario)
    access, hold = services.access, {"person_id": OTHER, "operation_id": "generated-hold"}
    if cause == "the holder is on hold":
        await services.bindings.hold_identity(**hold)
    else:
        services.grants.down = True
    model, metrics, clock = WakeModel([]), Metrics(), [now + timedelta(seconds=5)]
    settings = {"cooldown_seconds": 300, "backoff_max_seconds": 3600}
    poller = _poller(scenario, model, metrics, clock, access=access, **settings)
    policy = wake_policy(CognitionConfig(quiet_seconds=1, batch_min=1, **settings))
    pauses = []
    for _ in range(6):
        await tick(poller)
        assert await _claimed(scenario) == ("released", 0, None)
        again = await claim_store(scenario).next_look(UNIT, clock[0], policy, timedelta(hours=1))
        pauses.append(round((again - clock[0]).total_seconds()))
        clock[0] = again
    assert pauses == [300, 600, 1200, 2400, 3600, 3600]
    assert model.seen == []

    services.grants.down = False
    await services.bindings.release_identity_hold(**hold)
    await tick(poller)
    clock[0] += timedelta(hours=2)
    await tick(poller)
    assert await _claimed(scenario) == ("closed", 0, None)
    assert len(model.seen) == 1 and "Generated private words." in model.prompt()
    assert metrics.get("nora_cognition_wake_outcomes_total", outcome="access_unread") == 6
    assert not metrics.get("nora_wake_stimulus_parked_total")


async def test_a_waiting_input_spends_no_attempt_beside_one_closed_for_good(scenario):
    """Nothing can be shown: one input was hidden once claimed, the other waits for an answer."""
    await pointers(scenario)
    await _dropped(scenario, "played", {"lineage": (PLAY, PERSON)}, {})
    now = await scenario.now()
    await _verify(scenario, now)
    [waits] = await SqlGraphStimuli(scenario.engine).read(UNIT)
    await scenario.claim("hidden", state="hidden")
    gone = GraphStimulus(UNIT, "dependency", "hidden", now, "claim")
    access = _ManagedOutage(file_persons=scenario.persons, file_policy=scenario.policy)
    outcome = await runner(scenario, WakeModel([]), access=access).run(
        WakeClaim(GROUP, (waits, gone), now, "settled"))
    assert outcome == WakeClosed(left_out=(waits,), unreadable=(gone,), access_unread=True)


class _Faulty(_ManagedOutage):
    """An access layer with a programming fault, which no waiting mends."""

    def __init__(self, scenario, read):
        super().__init__(file_persons=scenario.persons, file_policy=scenario.policy)
        self.down, self.read = False, read

    async def person_refs(self):
        if self.read == "rights":
            raise RuntimeError("fixture fault")
        return await super().person_refs()

    async def lineage_snapshot(self, scopes):
        if self.read == "members":
            raise RuntimeError("fixture fault")
        return await super().lineage_snapshot(scopes)


@pytest.mark.parametrize("read", ["rights", "members"])
async def test_a_fault_in_the_access_layer_is_counted_like_any_other(scenario, read):
    await scenario.item("said")
    scenario.policy = replace(scenario.policy, _primary=UNIT)  # whose people have private chats
    wake = WakeClaim(GROUP, (observation("said"),), await scenario.now(), "settled")
    outcome = await runner(scenario, WakeModel([]), access=_Faulty(scenario, read)).run(wake)
    assert outcome == WakeFailed("error")


async def test_a_wake_cut_off_by_a_restart_takes_its_input_up_again_at_once(scenario):
    await pointers(scenario)
    store, now = claim_store(scenario), await scenario.now()
    await scenario.item("said")
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "said", now, "messages", ORIGIN, PERSON))
    policy = wake_policy(CognitionConfig(quiet_seconds=1, batch_min=1))
    at = now + timedelta(seconds=5)
    for pause in (0, 300, 600, 1200):  # each outage doubles the input's own pause
        at += timedelta(seconds=pause)
        await store.settle(await store.claim(GROUP, at, policy), WakeFailed("access_unread"), at)
    at += timedelta(seconds=2400)
    assert await store.claim(GROUP, at, policy) is not None
    await store.recover(at + timedelta(hours=2), timedelta(hours=1))
    assert await store.claim(GROUP, at + timedelta(hours=2, seconds=300), policy) is not None


async def _said(scenario, graph_id, at, *, private=False):
    """A message said at `at` in the unit's shared room, or in `OTHER`'s portal room."""
    room, person = (room_key(PORTAL, OTHER), OTHER) if private else (ORIGIN, PERSON)
    where = {"room": OTHER, "dm": True, "direct_owner": OTHER} if private else {}
    await scenario.item(graph_id, f"Generated words {graph_id}.", at=at, person=person,
                        origin_room=room, **where)
    if private:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).values(platform=PORTAL).where(
                MESSAGES.c.graph_id == graph_id))
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", graph_id, at, "messages", room, person))


async def _live(scenario, services, *, hours, plan):
    """How long each message `plan` has said at an hour waits, at the default pauses."""
    start = await scenario.now()
    clock, sent = [start], {}
    model = WakeModel([])
    poller = _poller(scenario, model, Metrics(), clock, access=services.access,
                     cooldown_seconds=300)
    for step in range(hours * 12):
        clock[0] = start + timedelta(minutes=5 * step)
        for graph_id, private in await plan(step / 12):
            sent[graph_id] = clock[0]
            await _said(scenario, graph_id, clock[0], private=private)
        for _ in range(3):  # the poller looks every half minute
            await tick(poller)
            clock[0] += timedelta(seconds=30)
    return {r["graph_id"]: r["settled"] - sent[r["graph_id"]] for r in await claim_rows(scenario)
            if r["state"] == "closed" and r["graph_id"] in sent}


async def test_a_private_message_after_an_outage_is_reflected_on_while_the_unit_is_busy(scenario):
    """An hourly shared message never restarts the pause of what waits in the private room."""
    rooms = scenario.policy.rooms()
    scenario.policy = Policy(rooms, _primary=UNIT,
                             _by_id={(r.platform, r.primary_id): r for r in rooms})
    services = await _managed(scenario)

    async def plan(hour):
        services.grants.down = hour < 3
        said = [(f"shared-{hour:.0f}", False)] if hour == int(hour) else []
        return said + {0: [("before", True)], 4.5: [("after", True)]}.get(hour, [])

    waited = await _live(scenario, services, hours=7, plan=plan)
    assert set(waited) == {"before", "after", *(f"shared-{hour}" for hour in range(7))}
    assert waited.pop("before") <= timedelta(hours=6)
    assert max(waited.values()) <= timedelta(minutes=5)


async def test_an_input_waiting_for_an_answer_holds_no_other_back(scenario):
    """One identity stays on hold; the play input that needs its answer waits by itself."""
    await pointers(scenario)
    await _dropped(scenario, "played", {"lineage": (PLAY, PERSON)}, {})
    await _verify(scenario, await scenario.now())
    services = await _managed(scenario)
    services.bindings.people["generated-stranger"] = ManagedPerson(
        "generated-stranger", PersonLifecycle.ACTIVE, display_name="Generated stranger")
    await services.bindings.hold_identity(
        person_id="generated-stranger", operation_id="generated-hold")

    async def plan(hour):
        return [(f"shared-{hour:.0f}", False)] if hour and hour == int(hour) else []

    waited = await _live(scenario, services, hours=10, plan=plan)
    assert len(waited) == 9 and max(waited.values()) <= timedelta(minutes=5)
    assert [(r["state"], r["attempts"]) for r in await claim_rows(scenario)
            if r["graph_id"] not in waited] == [("released", 0)]


async def test_only_access_that_cannot_be_read_spares_the_attempt(scenario):
    """A room the holder may not use is an answer, and counts as any other failure does."""
    rooms = scenario.policy.rooms()
    scenario.policy = Policy(rooms, _primary=UNIT,
                             _by_id={(r.platform, r.primary_id): r for r in rooms})
    portal = room_key(PORTAL, OTHER)
    now = await scenario.now()
    await scenario.item("not-allowed", room=OTHER, dm=True, person=OTHER, origin_room=portal)
    await SqlGraphStimuli(scenario.engine).append(
        GraphStimulus(UNIT, "new_item", "not-allowed", now, "messages", portal, OTHER))
    clock = [now + timedelta(seconds=5)]
    poller = _poller(scenario, WakeModel([]), Metrics(), clock)
    states = []
    for _ in range(3):
        await tick(poller)
        states.append((await _claimed(scenario))[:2])
        clock[0] += timedelta(hours=7)
    assert states == [("released", 1), ("released", 2), ("parked", 3)]
