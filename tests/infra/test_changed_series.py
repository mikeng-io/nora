"""A repeating reminder that is changed goes on from its next day and says no day twice."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace
from zoneinfo import ZoneInfo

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

    async def held(self):
        return (await _rows(self.scenario.engine, INTENTION))[self.base]

    async def write(self, trigger, **changes):
        context = replace(CONTEXT, clock=self.now, pass_id=f"request-{next(self.passes)}")
        at = f"{datetime.fromisoformat(trigger['at']):%a} {trigger['at']}"
        operation = opening(
            delivery="choose_moment", owed_to=PERSON, trigger={**trigger, "at": at},
            serves=self.parents, **{"citations": ["request"], **changes})
        with act_pass(ActAuthority(UNIT, pass_context=context),
                      shown=frozenset({"request", "health", *([self.base] if self.base else [])})):
            [outcome] = (await self.commit([operation]))["operations"]
        if outcome["status"] == "admitted":
            self.base = outcome["id"]
        return outcome

    async def revise(self, trigger=None, *, copied=False, **changes):
        """Restate the series as it is held, with what changed; `copied` also its position."""
        held = (await self.held())["trigger"]
        rule = {key: value for key, value in held["recurrence"].items()
                if copied or key not in ("anchor", "offset")}
        trigger = trigger or {}
        rule = {**rule, **trigger.get("recurrence", {})}
        if "until" in rule and "count" in rule:
            del rule["count"]
        return await self.write({**held, **trigger, "recurrence": rule}, op="revise",
                                base=self.base, content="Take the new vitamins", **changes)

    async def look(self, at):
        await self.published(at)
        await self.poller.poll()

    async def published(self, at):
        self.now = at
        await graph_clock(self.scenario.engine, lambda: self.now).run_once()

    async def through(self, first, last, hours=(21, 22)):
        for number in range(first, last + 1):
            for hour in hours:
                await self.look(day(number, hour))


@pytest.fixture
async def series(scenario):
    await scenario.item("request", body="Remind me of my vitamins")
    await intention(scenario, "health")

    async def opened(*parents, start=None, **rule):
        world, start = Series(scenario), start or day(1).astimezone(ZoneInfo("Asia/Hong_Kong"))
        world.parents, world.now = list(parents), start - _DAY
        outcome = await world.write({
            "kind": "time", "at": start.astimezone(UTC).isoformat(), "zone": str(start.tzinfo),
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
        await world.published(world.now)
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


_LONDON = ZoneInfo("Europe/London")
_MONTHS = [datetime(2027, month, number, 9, tzinfo=_LONDON)
           for month, number in ((1, 31), (2, 28), (3, 31), (4, 30))]
#: On 28 March there is no 01:30 in London.
_NIGHTS = [datetime(2027, 3, number, 1, 30, tzinfo=_LONDON) for number in (26, 27, 28, 29)]


@pytest.mark.parametrize("times", [1, 2, 3])
@pytest.mark.parametrize("said", [0, 1, 2])
@pytest.mark.parametrize("copied", [False, True], ids=["said-anew", "position-copied"])
@pytest.mark.parametrize(("rule", "slots"), [
    ({"every": "monthly", "count": 4}, _MONTHS), ({"until": _NIGHTS[-1].isoformat()}, _NIGHTS),
], ids=["last-of-the-month", "over-the-clock-change"])
async def test_a_series_keeps_its_own_days_however_often_and_whenever_it_is_changed(
    series, rule, slots, copied, said, times,
):
    slots = [at.astimezone(UTC) for at in slots]
    world = await series(start=slots[0].astimezone(_LONDON), **rule)
    for at in slots[:said]:
        await world.look(at)
    for number in range(times):
        world.now = slots[said] - (times - number) * _HOUR
        await _admitted(world.revise(copied=copied))
    for at in slots[said:]:
        await world.look(at - _HOUR / 2)  # a wrong earlier day would be said here
        await world.look(at)
    await world.look(slots[-1] + 40 * _DAY)
    assert world.said == slots


@pytest.mark.parametrize("change", ["next-day-restated", "another-hour"])
async def test_a_month_end_series_given_its_next_day_or_another_hour_stays_at_the_month_end(
    series, change,
):
    later = 2 * _HOUR if change == "another-hour" else 0 * _HOUR
    world = await series(start=_MONTHS[0], every="monthly", count=4)
    await world.look(_MONTHS[0].astimezone(UTC))
    world.now = datetime(2027, 2, 10, tzinfo=UTC)
    await _admitted(world.revise({"at": (_MONTHS[1] + later).isoformat()}))
    for at in _MONTHS[1:]:
        await world.look((at + later).astimezone(UTC) - _HOUR / 2)
        await world.look((at + later).astimezone(UTC))
    assert world.said[1:] == [(at + later).astimezone(UTC) for at in _MONTHS[1:]]


@pytest.mark.parametrize(("change", "after"), [
    (_AT_TEN, [day(4, 22), day(5, 22), day(6, 22), day(7, 22)]),
    ({"recurrence": {"interval": 2}}, [day(5), day(7)]),
], ids=["hour", "interval"])
async def test_a_position_copied_from_the_series_moves_no_day(series, change, after):
    world = await series(**_UNTIL)
    await world.through(1, 1)
    world.now = day(2, 9)
    await _admitted(world.revise())
    await world.through(2, 3)
    world.now = day(4, 9)
    if "at" not in change:  # from the day it began on, every other day
        change = {**change, "at": day(5).isoformat()}
    change = {**change, "recurrence": {
        **change.get("recurrence", {}), "anchor": day(1).isoformat(), "offset": 3}}
    await _admitted(world.revise(change, copied=True))
    await world.through(4, 9)
    assert world.said[3:] == after


async def test_a_new_series_is_stored_without_a_position_a_writer_gave_it(series):
    world = await series(**_UNTIL, anchor=day(-3).isoformat(), offset=2)
    assert (await world.held())["trigger"]["recurrence"] == {"every": "daily", **_UNTIL}


@pytest.mark.parametrize("before", [0, 1], ids=["first-day", "second-day"])
async def test_a_day_the_clock_published_after_the_change_read_the_time_does_not_end_the_series(
    series, before,
):
    world = await series(**_UNTIL)
    await world.through(1, before)
    await world.published(day(before + 1))
    world.now -= timedelta(seconds=1)
    await _admitted(world.revise())
    await world.through(before + 1, 9)
    assert world.said == [day(number) for number in range(1, 8)]


@pytest.mark.parametrize("under_way", [False, True], ids=["said-at-nine", "stopped-at-nine"])
async def test_a_day_whose_hour_is_changed_twice_that_evening_is_said_once(series, under_way):
    world = await series(until=day(3, 23).isoformat())
    await world.through(1, 1)

    async def change():
        await _admitted(world.revise({"at": day(2, 22).isoformat()}))

    if under_way:
        world.during["thinking"] = change
        await world.look(day(2))
    else:
        await world.look(day(2))
        await change()
    world.now = day(2, 21) + _HOUR / 2
    await _admitted(world.revise({"at": day(2, 23).isoformat()}))
    await world.through(2, 4, hours=(22, 23))
    assert world.said[1:] == [day(2, 23) if under_way else day(2), day(3, 23)]


async def test_every_day_still_owed_is_said_when_the_series_is_changed_again(series):
    world = await series(**_UNTIL)
    await world.look(day(1))
    world.failing = 5
    for number in (2, 3, 4):  # the second and the third day fail each time, the fourth is said
        await world.look(day(number))
    assert world.said == [day(1), day(4)] and not world.failing
    world.now = day(5, 9)
    for _ in range(3):
        await _admitted(world.revise())
        world.now += _HOUR
    await world.look(day(5, 12))
    await world.through(5, 9)
    assert world.said[2:] == [day(5, 12), day(5, 12), day(5), day(6), day(7)]


async def test_a_series_that_moves_with_its_person_is_said_on_the_next_evening_there(series):
    home = datetime(2026, 11, 2, 21, tzinfo=_LONDON)
    world = await series(start=home, until=day(5, 23).isoformat())
    await world.look(home.astimezone(UTC))  # five in the morning of the third in Hong Kong
    world.now = home.astimezone(UTC) + _HOUR
    await _admitted(world.revise({"at": day(2).isoformat(), "zone": "Asia/Hong_Kong"}))
    await world.through(2, 7)
    assert world.said[1:] == [day(2), day(3), day(4), day(5)]


async def test_new_words_for_a_series_that_was_changed_need_no_reason_for_its_time(series):
    world = await series(**_UNTIL)
    await world.through(1, 2)
    for _ in range(5):  # one more than a time may move without news
        world.now += _HOUR / 4
        await _admitted(world.revise(citations=[]))
    assert (await world.held())["date_moves"] == 0


_COUNT = {"count": 10}
_FROM_TOMORROW = {"at": day(3, 22).isoformat(), "recurrence": {"count": 5}}


@pytest.mark.parametrize(("rule", "changes", "told", "sent"), [
    (_COUNT, [(3, {}), (5, {})],
     "next on Saturday 2026-11-07 at 21:00 (Asia/Hong_Kong), then daily 5 more times in all.", 5),
    (_COUNT, [(3, {}), (5, {"recurrence": {"interval": 2}})],
     "next on Saturday 2026-11-07 at 21:00 (Asia/Hong_Kong), then daily, every 2, 5 more times in "
     "all.", 5),
    ({"count": 5}, [(2, _FROM_TOMORROW)],
     "next on Wednesday 2026-11-04 at 22:00 (Asia/Hong_Kong), then daily 3 more times in all.", 3),
    # Told three, she says that five more were meant.
    ({"count": 5}, [(2, _FROM_TOMORROW), (2, _FROM_TOMORROW)],
     "next on Wednesday 2026-11-04 at 22:00 (Asia/Hong_Kong), then daily 5 more times in all.", 5),
    ({"count": 4}, [(3, {})], "next on Thursday 2026-11-05 at 21:00 (Asia/Hong_Kong), for the "
     "last time.", 1),
], ids=["words-twice", "then-the-step", "same-number", "number-meant-as-more", "last-one"])
async def test_what_a_change_is_told_to_send_is_what_is_sent(series, rule, changes, told, sent):
    world = await series(**rule)
    number = 0
    for after, change in changes:
        await world.through(number + 1, after)
        number, world.now = after, day(after, 23)
        note = await _admitted(world.revise(change))
    assert note.endswith(told)
    said = len(world.said)
    await world.through(number + 1, number + 20)
    assert len(world.said) - said == sent


@pytest.mark.parametrize(("rule", "told", "sent"), [
    ({"until": day(2, 23).isoformat()}, "It is due now, for the last time.", 1),
    ({"count": 4}, "It is due now, and next on Wednesday 2026-11-04 at 21:00 (Asia/Hong_Kong), "
     "then daily 3 more times in all.", 3),
], ids=["last-day", "days-to-come"])
async def test_a_change_before_todays_send_has_gone_out_is_told_that_it_is_due_now(
    series, rule, told, sent,
):
    world = await series(**rule)
    await world.look(day(1))
    await world.published(day(2) + _HOUR / 6)  # due at nine and not sent yet
    assert (await _admitted(world.revise())).endswith(told)
    said = len(world.said)
    await world.look(day(2, 22))
    assert len(world.said) == said + 1
    await world.through(3, 9)
    assert len(world.said) == said + sent
