"""A repeating reminder that is changed goes on from its next day and says no day twice."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace

import pytest

from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.memory import ActAuthority, act_pass
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.memory.wire import graph_clock
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_leftovers import CONTEXT
from tests.infra.test_proactive_pass import ScriptedRunner, opening, setup
from tests.infra.test_retrieval_scope import PERSON, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention

_DAY = timedelta(days=1)
_HOUR = timedelta(hours=1)


def day(number: float, hour: int = 21) -> datetime:
    """Day `number` of the series at `hour` in Hong Kong; its first is Monday 2 November 2026."""
    return datetime(2026, 11, 1, hour - 8, tzinfo=UTC) + number * _DAY


class Series:
    """A daily reminder at nine, its clock, its proactive loop and the hours it was said at."""

    def __init__(self, scenario):
        self.scenario, self.now, self.said, self.passes = scenario, day(0), [], count()
        self.during, self.failing, self.base = {}, 0, None
        self.parents = []
        world = self

        class Sender(SinkSender):
            async def send(self, *args, **kwargs):
                await world.meanwhile("sending")
                world.said.append(world.now)
                return await super().send(*args, **kwargs)

        class Runner(ScriptedRunner):
            async def invoke(self, **call):
                if world.failing:
                    world.failing -= 1
                    raise RuntimeError("generated failure before the send")
                await world.meanwhile("thinking")
                self.scripts = iter([(("message_send", {"text": "Take your vitamins"}),)])
                return await super().invoke(**call)

        self.poller, _, services = setup(
            scenario, Runner(), sender=Sender(), now=lambda: self.now)
        store = self.poller._proactive._acts._store
        reserve = store.reserve

        async def reserved(act):
            await world.meanwhile("cleared")  # every look before the send has said yes
            return await reserve(act)

        store.reserve = reserved
        self.commit = _make_graph_commit(SimpleNamespace(
            intention_admission=services.admission, metrics=services.metrics,
            now_fn=lambda: self.now))

    async def meanwhile(self, moment):
        if change := self.during.pop(moment, None):
            await change()

    async def write(self, trigger, **changes):
        context = replace(CONTEXT, clock=self.now, pass_id=f"request-{next(self.passes)}")
        at = f"{datetime.fromisoformat(trigger['at']):%a} {trigger['at']}"
        operation = opening(
            delivery="choose_moment", owed_to=PERSON, citations=["request"],
            trigger={**trigger, "at": at},
            serves=self.parents, **changes)
        with act_pass(ActAuthority(UNIT, pass_context=context),
                      shown=frozenset({"request", "health", *([self.base] if self.base else [])})):
            [outcome] = (await self.commit([operation]))["operations"]
        if outcome["status"] == "admitted":
            self.base = outcome["id"]
        return outcome

    async def revise(self, trigger=None, **changes):
        """Restate the series as it is held, with what changed."""
        held = (await _rows(self.scenario.engine, INTENTION))[self.base]["trigger"]
        rule = {key: value for key, value in held["recurrence"].items()
                if key not in ("anchor", "offset")}
        trigger = trigger or {}
        rule = {**rule, **trigger.get("recurrence", {})}
        if "until" in rule and "count" in rule:
            del rule["count"]
        return await self.write({**held, **trigger, "recurrence": rule}, op="revise",
                                base=self.base, content="Take the new vitamins", **changes)

    async def look(self, at):
        self.now = at
        await graph_clock(self.scenario.engine, lambda: self.now).run_once()
        await self.poller.poll()

    async def through(self, first, last, hours=(21, 22)):
        for number in range(first, last + 1):
            for hour in hours:
                await self.look(day(number, hour))


@pytest.fixture
async def series(scenario):
    await scenario.item("request", body="Remind me of my vitamins")
    await intention(scenario, "health")

    async def opened(*parents, **rule):
        world = Series(scenario)
        world.parents = list(parents)
        outcome = await world.write({
            "kind": "time", "at": day(1).isoformat(), "zone": "Asia/Hong_Kong",
            "recurrence": {"every": "daily", **rule}})
        assert outcome["status"] == "admitted", outcome
        return world
    return opened


async def _admitted(change):
    outcome = await change
    assert outcome["status"] == "admitted", outcome
    return outcome["note"]


_UNTIL = {"until": day(7, 23).isoformat()}
_AT_TEN = {"at": day(4, 22).isoformat()}


@pytest.mark.parametrize(("change", "after"), [
    ({}, [day(4), day(5), day(6), day(7)]),
    ({"recurrence": {"until": day(5).isoformat()}}, [day(4), day(5)]),
    ({"recurrence": {"interval": 2}}, [day(5), day(7)]),
    (_AT_TEN, [day(4, 22), day(5, 22), day(6, 22), day(7, 22)]),
], ids=["content", "end", "interval", "hour"])
async def test_a_series_changed_between_two_days_goes_on_from_the_next(series, change, after):
    world = await series(**_UNTIL)
    await world.through(1, 3)
    world.now = day(4, 9)
    note = await _admitted(world.revise(change))
    assert f"on {after[0] + 8 * _HOUR:%A %Y-%m-%d at %H:%M}" in note
    await world.through(4, 9)
    assert world.said == [day(1), day(2), day(3), *after]


@pytest.mark.parametrize("change", [
    {}, {"recurrence": {"interval": 2}}, _AT_TEN,
], ids=["content", "interval", "hour"])
async def test_a_counted_series_counts_the_days_already_said(series, change):
    world = await series(count=6)
    await world.through(1, 3)
    world.now = day(4, 9)
    await _admitted(world.revise(change))
    await world.through(4, 5)
    world.now = day(6, 9)
    await _admitted(world.revise())  # changed twice, it still counts them all
    await world.through(6, 14)
    assert len(world.said) == len(set(world.said)) == 6


@pytest.mark.parametrize(("hour", "change", "after"), [
    (20, {}, [day(3), day(4)]),
    (20, {"at": day(3, 22).isoformat()}, [day(3, 22), day(4, 22)]),
    (21, {}, [day(4)]),
    (21, {"at": day(3, 22).isoformat()}, [day(4, 22)]),
], ids=["before", "before-to-later", "after", "after-to-later"])
async def test_a_series_changed_on_the_day_says_that_day_once(series, hour, change, after):
    world = await series(until=day(4, 23).isoformat())
    await world.through(1, 2)
    if hour == 21:
        await world.look(day(3))
    world.now = day(3, hour) + timedelta(minutes=30)
    note = await _admitted(world.revise(change))
    assert f"on {after[0] + 8 * _HOUR:%A %Y-%m-%d at %H:%M}" in note
    said = len(world.said)
    await world.through(3, 6)
    assert world.said[said:] == after


@pytest.mark.parametrize("published", [False, True], ids=["before-the-clock", "after-the-clock"])
async def test_days_missed_while_nora_was_off_are_still_said_late(series, published):
    world = await series(**_UNTIL)
    await world.through(1, 2)
    world.now = day(5, 9)
    if published:
        await graph_clock(world.scenario.engine, lambda: world.now).run_once()
    await _admitted(world.revise())
    await world.look(day(5, 10))
    assert world.said[2:] == [day(5, 10)] * 2  # the third and the fourth day
    await world.through(5, 9)
    assert world.said[4:] == [day(5), day(6), day(7)]


async def test_a_day_that_failed_before_a_later_one_was_said_is_still_said(series):
    world = await series(**_UNTIL)
    await world.look(day(1))
    world.failing = 2
    await world.look(day(2))
    await world.look(day(3))  # the second day fails again and the third is said
    assert world.said == [day(1), day(3)]
    world.now = day(4, 9)
    await _admitted(world.revise())
    await world.look(day(4, 10))
    await world.through(4, 9)
    assert world.said[2:] == [day(4, 10), day(4), day(5), day(6), day(7)]


@pytest.mark.parametrize("parents", [(), ("health",)], ids=["alone", "for-a-parent"])
@pytest.mark.parametrize("moment", ["thinking", "cleared", "sending"])
async def test_a_day_under_way_when_the_series_changes_is_said_once_and_the_next_one_too(
    series, moment, parents,
):
    # What a send for a parent leaves behind must not hold back the days after it.
    world = await series(*parents, until=day(2, 23).isoformat())

    async def change():
        await _admitted(world.revise())

    world.during[moment] = change
    await world.look(day(1))
    assert not world.during
    await world.look(day(1) + timedelta(minutes=10))
    await world.look(day(1, 22))
    assert len(world.said) == 1
    await world.through(2, 4)
    assert world.said[1:] == [day(2)]


async def test_a_series_with_nothing_to_come_is_not_changed(series):
    world = await series(**_UNTIL)
    await world.through(1, 3)
    held = world.base
    refused = await world.revise({"recurrence": {"until": day(3).isoformat()}})
    assert refused["reason"] == "series_over" and "Drop it" in refused["note"]
    assert (await _rows(world.scenario.engine, INTENTION))[held]["state"] == "open"


async def test_what_has_not_begun_or_does_not_repeat_is_kept_as_it_was_written(series):
    world = await series(**_UNTIL)
    await _admitted(world.revise())
    held = (await _rows(world.scenario.engine, INTENTION))[world.base]["trigger"]
    assert held["at"] == day(1).isoformat() and "offset" not in held["recurrence"]

    world.base = None
    once = {"kind": "time", "at": day(2).isoformat(), "zone": "Asia/Hong_Kong"}
    await _admitted(world.write(once))
    await _admitted(world.write(once, op="revise", base=world.base, content="Collect both"))
    assert (await _rows(world.scenario.engine, INTENTION))[world.base]["trigger"] == once
