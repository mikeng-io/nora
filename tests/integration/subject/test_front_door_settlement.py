"""Owner-bound settlement for the live front door."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.rebuilt.journey_turns import observed_turn
from evals.rebuilt.journey_wakes import _await_wake
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    REGISTRY,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    BRIDGE_ACTION,
    BRIDGE_WORK,
    MESSAGES,
    PARTICIPATION_WINDOW_STATE,
)
from nora.subject.effects import effect_boundary
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver, envelope
from scripts.cognition_loop import state

pytestmark = pytest.mark.integration


def _driver(url: str) -> JourneyDriver:
    driver = object.__new__(JourneyDriver)
    driver.engine = create_sql_engine(url)
    driver.task = None
    driver.opening_wakes = set()
    driver.subject = SimpleNamespace(
        unit="generated-unit", cfg=SimpleNamespace(),
        deps=SimpleNamespace(clock=lambda: datetime(2020, 1, 1, tzinfo=UTC), metrics=None))
    return driver


async def _work(conn, *, kind="turn", state="done", result=None, payload=None) -> int:
    return int((await conn.execute(sa.insert(BRIDGE_WORK).values(
        event_id=None, kind=kind, ordinal=0, platform="signal",
        account_key="acct", conversation_id="g1", payload=payload or {},
        result=result, state=state,
    ).returning(BRIDGE_WORK.c.id))).scalar_one())


async def _action(conn, work_id: int, *, state="confirmed", action_id=None) -> None:
    await conn.execute(sa.insert(BRIDGE_ACTION).values(
        action_id=action_id or f"action-{work_id}", platform="signal",
        account_key="acct", owner_kind="work", owner_id=f"w-{work_id}",
        owner_generation=0, op="send", request={"text": "same body"},
        request_hash=f"hash-{work_id}", state=state,
    ))


async def test_turn_actions_are_bound_to_their_own_work_owner(clean_pg_url):
    """Two same-body inputs close together: the first turn's confirmed action
    is visible in the same table, and the second turn still cannot borrow it."""
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            first = await _work(conn, result={"disposition": "send_reply"})
            second = await _work(conn, result={"disposition": "send_reply"})
            await _action(conn, first)

        first_actions = await driver.wait_turn_settled({"id": first}, seconds=1)
        assert [a["owner_id"] for a in first_actions] == [f"w-{first}"]
        with pytest.raises(EvidenceError, match="without owned action evidence"):
            await driver.wait_turn_settled({"id": second}, seconds=1)
    finally:
        await driver.engine.dispose()


async def test_typed_non_delivery_settles_with_no_action(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            silent = await _work(conn, result={"disposition": "silent"})
            skipped = await _work(conn, state="intentional_skip",
                                  result={"admission": "rejected"})
        assert await driver.wait_turn_settled({"id": silent}, seconds=1) == []
        assert await driver.wait_turn_settled({"id": skipped}, seconds=1) == []
    finally:
        await driver.engine.dispose()


async def test_a_terminal_send_without_owned_action_is_an_error(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            foreign = await _work(conn, result={"disposition": "send_reply"})
            missing = await _work(conn, result={"disposition": "send_reply"})
            await _action(conn, foreign)
        with pytest.raises(EvidenceError, match="without owned action evidence"):
            await driver.wait_turn_settled({"id": missing}, seconds=1)
    finally:
        await driver.engine.dispose()


async def test_turn_settlement_waits_while_its_work_owes_no_terminal_answer(clean_pg_url):
    """Zero actions is not settlement while the turn itself is still running."""
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            running = await _work(conn, state="running", result={})
        with pytest.raises(TimeoutError):
            await driver.wait_turn_settled({"id": running}, seconds=.2)
    finally:
        await driver.engine.dispose()


async def test_declined_engagement_is_typed_non_delivery_without_turn_work(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        ctx = {"work": [], "event": {"admission": {"engage": False, "reason": "generated"}}}
        assert await driver.wait_turn_settled(ctx, seconds=1) == []
    finally:
        await driver.engine.dispose()


async def test_a_restored_same_body_closure_does_not_close_the_expected_graph_claim(
        clean_pg_url):
    """Wake closure binds the input's platform message identity, never body text."""
    driver = _driver(clean_pg_url)
    at = datetime(2020, 1, 1, tzinfo=UTC)
    try:
        async with driver.engine.begin() as conn:
            for graph_id in ("restored-message", "expected-message"):
                await conn.execute(sa.insert(REGISTRY).values(
                    id=graph_id, unit="generated-unit", kind="item"))
                await conn.execute(sa.insert(GRAPH_STIMULUS).values(
                    unit="generated-unit", kind="new_item", graph_id=graph_id,
                    eligible_at=at, source="generated", room="signal:g1",
                    occurrence=""))
            for graph_id, message_ref in (
                    ("restored-message", "restored-ref"),
                    ("expected-message", "1000")):
                await conn.execute(sa.insert(MESSAGES).values(
                    platform="signal", conversation_id="g1",
                    conversation_type="group", sender_id="miles",
                    sender_name="Miles", ts=1000, body="same body",
                    platform_message_id=message_ref, graph_id=graph_id,
                    unit="generated-unit"))
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                unit="generated-unit", kind="new_item",
                graph_id="restored-message", occurrence="", claimant="wake",
                pass_id="wake:" + "restored", state="closed", claimed=at,
                settled=at + timedelta(seconds=1)))

        driver.opening_wakes = {("generated-unit", "wake:restored")}
        pending = [{
            "event": {"platform": "signal", "conversation_id": "g1"},
            "incoming": envelope(SimpleNamespace(_account_key="acct"), "g1", 1000,
                                 body="same body"),
            "at_ms": 1000,
        }]
        async def wait(seconds):
            return await _await_wake(
                driver, engine=driver.engine, scope=driver.subject, pending=pending,
                seen_wakes=set(driver.opening_wakes), wanted=1, seconds=seconds)

        with pytest.raises(TimeoutError):
            await wait(.2)
        assert "wake" not in pending[0]

        async with driver.engine.begin() as conn:
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                unit="generated-unit", kind="new_item",
                graph_id="expected-message", occurrence="", claimant="wake",
                pass_id="wake:" + "expected", state="closed", claimed=at,
                settled=at + timedelta(seconds=2)))
        assert await wait(1) == ("generated-unit", "wake:expected")
        assert pending[0]["wake"]["id"] == pending[0]["pass_id"] == "wake:expected"
    finally:
        await driver.engine.dispose()


async def test_participation_settlement_binds_the_stimulus_window_and_owner(
    clean_pg_url, tmp_path,
):
    """The turn observation waits through a noted candidate and then its exact fire."""
    driver = _driver(clean_pg_url)
    scope = SimpleNamespace(unit=driver.subject.unit, rooms=(("signal", "g1"),), profile_keys=())
    try:
        boundary = await effect_boundary(driver.engine)
        before = await state.snapshot(
            driver.engine, unit=scope.unit, rooms=scope.rooms, profile_keys=scope.profile_keys,
            now_ms=driver.semantic_now_ms(), metrics=None)
        async with driver.engine.begin() as conn:
            candidate = await _work(
                conn, kind="participation", result={"candidate": {"noted_ms": 900}})
            foreign = await _work(
                conn, kind="participation_fire",
                payload={"window_end_ms": 2000}, result={"outcome": "sent"})
            await _action(conn, foreign)

        candidate_row = {"id": candidate, "kind": "participation", "state": "done",
                         "platform": "signal", "conversation_id": "g1",
                         "result": {"candidate": {"noted_ms": 900}}}
        ctx = {"index": 0, "input": "quiet candidate", "at_ms": 900, "event_id": "generated",
               "event": {"state": "done", "admission": {"engage": False}},
               "work": [candidate_row], "engine": driver.engine, "boundary": boundary, "cursor": 0}

        async def observe(seconds):
            return await observed_turn(
                ctx, subject=driver.subject, driver=driver,
                evidence=SimpleNamespace(since=lambda _: []),
                scope=scope, output=tmp_path, judges=None, models=("a", "b"),
                expectations=[], earlier_wakes=(), fire_seconds=seconds, before=before)

        with pytest.raises(TimeoutError):
            await observe(.2)
        async with driver.engine.begin() as conn:
            await conn.execute(sa.update(BRIDGE_WORK).where(BRIDGE_WORK.c.id == candidate).values(
                result={"candidate": {"noted_ms": 900, "folded_ms": 1000}}))
            await conn.execute(sa.insert(PARTICIPATION_WINDOW_STATE).values(
                platform="signal", conversation_id="g1", last_window_end_at=2000))
            correct = await _work(
                conn, kind="participation_fire", state="running",
                payload={"window_end_ms": 1000}, result={})

        with pytest.raises(TimeoutError):
            await observe(.2)

        async with driver.engine.begin() as conn:
            await _action(conn, correct)
            await conn.execute(sa.update(PARTICIPATION_WINDOW_STATE).values(
                last_window_end_at=999))
            await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == correct).values(state="done", result={"outcome": "sent"}))
        with pytest.raises(TimeoutError):
            await observe(.2)
        async with driver.engine.begin() as conn:
            await conn.execute(sa.update(PARTICIPATION_WINDOW_STATE).values(
                last_window_end_at=2000))
        row, _ = await observe(1)
        assert row["trajectory"]["settlement"]["participation"] == {
            "candidate_id": candidate, "window_end_ms": 1000, "fire_id": correct,
            "state": "done", "result": {"outcome": "sent"},
            "actions": [{"id": f"action-{correct}", "state": "confirmed"}],
        }
    finally:
        await driver.engine.dispose()
