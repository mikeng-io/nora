"""Each wait kind settles on its owner's rows; a declined admission is typed, not raised."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from evals.frontdoor import SETTLERS, Admitted, settle_turn
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM, REGISTRY
from nora.infra.sql.schema import MESSAGES, PARTICIPATION_WINDOW_STATE
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import DECLINED_AT_ADMISSION, JourneyDriver, envelope
from tests.integration.subject.test_front_door_settlement import _action, _driver, _work
from tests.integration.subject.test_journey_declared_inputs import _running, _world

pytestmark = pytest.mark.fresh_database
AT = datetime(2020, 1, 1, tzinfo=UTC)


def _admitted(event=None, work=()) -> Admitted:
    incoming = envelope(SimpleNamespace(_account_key="acct"), "g1", 1000, body="generated input")
    return Admitted(incoming, event or {"id": "generated-event", "state": "done"}, list(work))


async def test_the_three_wait_kinds_are_each_bound_to_a_settler():
    assert set(SETTLERS) == {"turn_settled", "participation_settled", "wake_closed"}
    assert len(set(SETTLERS.values())) == 3


async def test_a_turn_wait_settles_on_the_actions_its_own_work_owns(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            turn = await _work(conn, result={"disposition": "send_reply"})
            other = await _work(conn, result={"disposition": "send_reply"})
            await _action(conn, turn)
            await _action(conn, other, action_id="foreign")
        admitted = _admitted(work=[{"id": turn, "kind": "turn", "state": "done",
                                    "result": {"disposition": "send_reply"}}])
        settled = await SETTLERS["turn_settled"](driver, admitted, 1)
        assert (settled.state, settled.text) == ("delivered", "same body")
        assert settled.receipt["actions"] == [f"action-{turn}"]
    finally:
        await driver.engine.dispose()


async def test_a_rejected_send_is_a_typed_silence_not_an_error(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            turn = await _work(conn, result={"disposition": "send_reply"})
            await _action(conn, turn, state="rejected")
        admitted = _admitted(work=[{"id": turn, "kind": "turn", "state": "done",
                                    "result": {"disposition": "send_reply"}}])
        settled = await settle_turn(driver, admitted, 1)
        assert (settled.state, settled.reason) == ("silent", "delivery_rejected")
    finally:
        await driver.engine.dispose()


async def test_a_participation_wait_settles_on_its_fire_and_the_fires_actions(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            candidate = await _work(conn, kind="participation", result={
                "candidate": {"noted_ms": 900, "folded_ms": 1000}})
            fire = await _work(conn, kind="participation_fire", payload={"window_end_ms": 1000},
                               result={"outcome": "sent"})
            await conn.execute(sa.insert(PARTICIPATION_WINDOW_STATE).values(
                platform="signal", conversation_id="g1", last_window_end_at=2000))
            await _action(conn, fire)
        admitted = _admitted(work=[{"id": candidate, "kind": "participation", "state": "done",
                                    "platform": "signal", "conversation_id": "g1",
                                    "result": {"candidate": {"folded_ms": 1000}}}])
        settled = await SETTLERS["participation_settled"](driver, admitted, 1)
        assert settled.state == "delivered"
        assert settled.receipt["fire"] == fire and settled.receipt["candidate"] == candidate
        with pytest.raises(EvidenceError, match="participation work"):
            await SETTLERS["participation_settled"](driver, _admitted(), 1)
    finally:
        await driver.engine.dispose()


async def test_a_wake_wait_settles_on_the_claim_its_own_message_closes(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            for graph_id, message_ref in (("other", "restored"), ("own", "1000")):
                await conn.execute(sa.insert(REGISTRY).values(
                    id=graph_id, unit="generated-unit", kind="item"))
                await conn.execute(sa.insert(GRAPH_STIMULUS).values(
                    unit="generated-unit", kind="new_item", graph_id=graph_id, eligible_at=AT,
                    source="generated", room="signal:g1", occurrence=""))
                await conn.execute(sa.insert(MESSAGES).values(
                    platform="signal", conversation_id="g1", conversation_type="group",
                    sender_id="miles", sender_name="Miles", ts=1000, body="x",
                    platform_message_id=message_ref, graph_id=graph_id, unit="generated-unit"))
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                unit="generated-unit", kind="new_item", graph_id="other", occurrence="",
                claimant="wake", pass_id="wake:" + "other", state="closed", claimed=AT,
                settled=AT + timedelta(seconds=1)))
        with pytest.raises(TimeoutError):
            await SETTLERS["wake_closed"](driver, _admitted(), .2)
        async with driver.engine.begin() as conn:
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                unit="generated-unit", kind="new_item", graph_id="own", occurrence="",
                claimant="wake", pass_id="wake:" + "own", state="closed", claimed=AT,
                settled=AT + timedelta(seconds=2)))
        settled = await SETTLERS["wake_closed"](driver, _admitted(), 1)
        assert (settled.state, settled.receipt) == (
            "settled", {"wake": "wake:own", "graph": "own"})
    finally:
        await driver.engine.dispose()


async def test_an_admission_that_declines_a_declared_input_is_typed_not_raised(
    clean_pg_url, evaluation_config, tmp_path, monkeypatch,
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    async with _world(clean_pg_url, tmp_path, "declined") as subject:
        driver = JourneyDriver(subject)
        async with _running(driver) as runtime:
            reader = runtime.readers[0]
            now = int(time.time() * 1000)
            declared = envelope(reader, "unlisted-generated-room", now)
            incoming, event, work = await driver.ingress_declared(declared)
            assert incoming is declared
            assert event["state"] == "intentional_skip"
            assert event["outcome"] == DECLINED_AT_ADMISSION
            settled = await settle_turn(driver, Admitted(incoming, event, work), 1)
            assert (settled.state, settled.reason) == (DECLINED_AT_ADMISSION, None)
