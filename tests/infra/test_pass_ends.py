"""Why a pass of hers ended without an end of its own, and which pass took its work up again: noted
where its claims are settled, recovered and taken again, never worked out from what looks alike."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.usage_api import PassesQuery, UsageReads
from nora.domain.usage import observe_stop
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.infra.sql.usage import SqlUsage, cut_off
from nora.memory import WakeClosed, WakeFailed, wake_lane
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from tests.infra.test_proactive_claims import DUE, seed_due
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_usage_door import row
from tests.infra.test_wake_claims import GROUP, POLICY, claim_store, stimulus

BOUND = timedelta(minutes=10)
LATE = AT + BOUND + timedelta(seconds=1)


class Told:
    def __init__(self, engine: Any) -> None:
        self.record = SqlUsage(engine)
        self.reads = UsageReads(self.record, "UTC", str)

    async def asked(self, *pass_ids: str, at: Any = AT, occasion: str = "wake") -> None:
        """Each asked a model once, and the answer came."""
        await self.record.add_calls([row(UNIT, id_, occasion, at=at) for id_ in pass_ids])

    async def of(self, pass_id: str) -> tuple[Any, ...]:
        one = await self.reads.one(pass_id)
        assert one is not None
        [listed] = [item for item in (await self.reads.passes(PassesQuery(), None, 50)).items
                    if item.id == pass_id]
        assert listed.model_dump() == {
            name: value for name, value in one.model_dump().items() if name in listed.model_dump()}
        return one.outcome, one.reason, one.taken_up_again and one.taken_up_again.id


@pytest.fixture
def told(scenario: Any) -> Told:
    return Told(scenario.engine)


async def test_a_killed_reflection_is_cut_off_once_no_process_can_still_run_it(scenario, told):
    await stimulus(scenario, "generated")
    killed = await claim_store(scenario).claim(GROUP, AT, POLICY)
    await told.asked(killed.pass_id)
    after_release = claim_store(scenario)
    await after_release.recover(AT + BOUND / 2, BOUND)
    assert await told.of(killed.pass_id) == ("running", None, None)
    await after_release.recover(LATE, BOUND)
    assert await told.of(killed.pass_id) == ("failed", "restarted", None)

    # Something new came meanwhile, so the next pass takes up more than the same things.
    await stimulus(scenario, "newer")
    again = await after_release.claim(GROUP, LATE, POLICY)
    assert await told.of(killed.pass_id) == ("failed", "restarted", None)  # not in the list yet
    await told.asked(again.pass_id, at=LATE)
    await after_release.settle(again, WakeClosed(), LATE)
    assert await told.of(killed.pass_id) == ("failed", "restarted", again.pass_id)
    assert await told.of(again.pass_id) == ("done", None, None)


async def test_a_reflection_that_an_older_process_still_ends_is_not_said_to_be_cut_off(
    scenario, told,
):
    await stimulus(scenario, "generated")
    older = await claim_store(scenario).claim(GROUP, AT, POLICY)
    await told.asked(older.pass_id)
    assert await SqlRoomHolds(scenario.engine, work=True).take(wake_lane(UNIT), "older")
    await claim_store(scenario).recover(LATE, BOUND)
    assert await told.of(older.pass_id) == ("failed", "error", None)


async def test_one_that_this_process_could_not_settle_is_no_restart(scenario, told):
    await stimulus(scenario, "generated")
    store = claim_store(scenario)
    unsettled = await store.claim(GROUP, AT, POLICY)
    await told.asked(unsettled.pass_id)
    await store.recover(LATE, BOUND)
    assert await told.of(unsettled.pass_id) == ("failed", "error", None)


@pytest.mark.parametrize(("stopping", "reason"), [(True, "restarted"), (False, "error")])
async def test_a_reflection_stopped_between_two_calls_is_cut_off_only_by_the_end_of_its_process(
    scenario, told, stopping, reason,
):
    await stimulus(scenario, "generated")
    store = claim_store(scenario)
    claim = await store.claim(GROUP, AT, POLICY)
    await told.asked(claim.pass_id)
    stop = asyncio.Event()
    if stopping:
        stop.set()
    with observe_stop(stop):
        await store.settle(claim, WakeFailed("cancelled"), AT)
    assert await told.of(claim.pass_id) == ("failed", reason, None)


async def test_the_way_to_the_later_pass_leads_past_one_that_asked_nothing(scenario, told):
    await stimulus(scenario, "generated")
    store = claim_store(scenario)
    first = await store.claim(GROUP, AT, POLICY)
    await told.asked(first.pass_id)
    await store.settle(first, WakeFailed("error"), AT)
    unread = await store.claim(GROUP, AT + BOUND, POLICY)
    await store.settle(unread, WakeFailed("access_unread"), AT + BOUND)
    third_at = AT + 6 * BOUND
    third = await store.claim(GROUP, third_at, POLICY)
    await told.asked(third.pass_id, at=third_at)
    assert await told.of(first.pass_id) == ("failed", "error", third.pass_id)


async def test_a_failed_pass_leads_to_the_first_of_two_that_share_what_it_left(scenario, told):
    await stimulus(scenario, "one")
    await stimulus(scenario, "two")
    store = claim_store(scenario)
    failed = await store.claim(GROUP, AT, POLICY)
    assert len(failed.stimuli) == 2
    await told.asked(failed.pass_id)
    await store.settle(failed, WakeFailed("error"), AT)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.graph_id == "two").values(eligible_at=AT + 9 * BOUND))
    first = await store.claim(GROUP, AT + 6 * BOUND, POLICY)
    await store.settle(first, WakeClosed(), first.claimed)
    second = await store.claim(GROUP, AT + 12 * BOUND, POLICY)
    assert [s.graph_id for s in (*first.stimuli, *second.stimuli)] == ["one", "two"]
    await told.asked(first.pass_id, at=first.claimed)
    await told.asked(second.pass_id, at=second.claimed)
    assert await told.of(failed.pass_id) == ("failed", "error", first.pass_id)


@pytest.mark.parametrize(("outcome", "known"), [
    ("failed", "rate_limited"), ("timeout", "provider_timeout"), ("failed", "provider_error"),
    ("timeout", "error")],  # the turn's own time was up
    ids=["rate limited", "provider timed out", "provider failed", "turn timed out"])
async def test_the_end_of_the_process_hides_no_cause_that_is_known(scenario, told, outcome, known):
    await told.record.add_calls([
        row(UNIT, "limited", "wake", at=AT, outcome=outcome, error_type=known)])
    async with scenario.engine.begin() as conn:
        await cut_off(conn, {"limited"})
    assert await told.of("limited") == ("failed", known, None)


async def test_what_a_good_reflection_left_out_does_not_make_it_a_failed_one(scenario, told):
    await stimulus(scenario, "shown")
    await stimulus(scenario, "left")
    store = claim_store(scenario)
    good = await store.claim(GROUP, AT, POLICY)
    await told.asked(good.pass_id)
    [left] = [s for s in good.stimuli if s.graph_id == "left"]
    await store.settle(good, WakeClosed(left_out=(left,)), AT)
    later = await store.claim(GROUP, LATE, POLICY)
    await told.asked(later.pass_id, at=LATE)
    assert await told.of(good.pass_id) == ("done", None, None)


@pytest.mark.parametrize(("ends", "reason"), [
    ("killed", "restarted"), ("stopped", "restarted"), ("room held", "error"),
    ("not settled", "error"), ("failed", "error")])
async def test_a_reminder_that_was_cut_off_says_so_and_leads_to_the_one_that_was_said(
    scenario, told, ends, reason,
):
    await seed_due(scenario)
    first, later = SqlProactiveClaims(scenario.engine), SqlProactiveClaims(scenario.engine)
    [due] = await first.due_intentions(DUE)
    claim = await first.claim(due, DUE)
    await told.asked(claim.pass_id, occasion="proactive")
    if ends in ("stopped", "failed"):
        stop = asyncio.Event()
        stop.set()
        with observe_stop(stop):
            await first.settle(claim, DUE, unfinished=ends)
    else:
        if ends == "room held":
            assert await SqlRoomHolds(scenario.engine).take(f"signal:{ROOM}", "older")
        await (first if ends == "not settled" else later).recover(DUE + BOUND, BOUND)
    at = DUE + 2 * BOUND
    [due] = await later.due_intentions(at)
    again = await later.claim(due, at)
    await told.asked(again.pass_id, at=at, occasion="proactive")
    assert await told.of(claim.pass_id) == ("failed", reason, again.pass_id)


async def test_a_reminder_is_looked_for_under_the_slot_its_room_is_held_by(scenario, told):
    await seed_due(scenario)
    older = SqlProactiveClaims(scenario.engine)
    newer = SqlProactiveClaims(
        scenario.engine, hold_room=lambda *of: {
            (f"signal:{ROOM}", UNIT): "signal:first-id"}[of])
    [due] = await older.due_intentions(DUE)
    claim = await older.claim(due, DUE)
    await told.asked(claim.pass_id, occasion="proactive")
    assert await SqlRoomHolds(scenario.engine).take("signal:first-id", "older")
    await newer.recover(DUE + BOUND, BOUND)
    assert await told.of(claim.pass_id) == ("unknown", None, None)  # till it is tried again


async def test_a_reminder_held_back_did_not_fail(scenario, told):
    await seed_due(scenario)
    store = SqlProactiveClaims(scenario.engine)
    [due] = await store.due_intentions(DUE)
    held = await store.claim(due, DUE)
    await told.asked(held.pass_id, occasion="proactive")
    await store.settle(held, DUE, unfinished="held")
    at = DUE + BOUND
    [due] = await store.due_intentions(at)
    again = await store.claim(due, at)
    await told.asked(again.pass_id, at=at, occasion="proactive")
    assert await told.of(held.pass_id) == ("unknown", None, None)


async def test_a_private_room_leaves_no_mark_of_what_was_taken_up(scenario, told):
    await told.record.add_calls([row(None, None)])
    async with scenario.engine.connect() as conn:
        [kept] = (await conn.execute(sa.text("SELECT * FROM model_call"))).mappings()
    assert (kept["woken_by"], kept["taken_up_by"], kept["pass_id"]) == (None, None, None)
