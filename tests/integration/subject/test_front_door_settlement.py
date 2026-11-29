"""Owner-bound settlement for the live front door."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    REGISTRY,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    BRIDGE_ACTION,
    BRIDGE_WORK,
    COGNITION_WAKE,
    MESSAGES,
    STIMULUS,
)
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver

pytestmark = pytest.mark.integration


def _driver(url: str) -> JourneyDriver:
    driver = object.__new__(JourneyDriver)
    driver.engine = create_sql_engine(url)
    driver.task = None
    driver.subject = SimpleNamespace(
        unit="generated-unit",
        deps=SimpleNamespace(clock=lambda: datetime(2020, 1, 1, tzinfo=UTC)))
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
                    ("expected-message", "expected-ref")):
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

        with pytest.raises(TimeoutError):
            await driver.wait_graph_claim_closed(
                unit="generated-unit", platform="signal", conversation_id="g1",
                platform_message_id="expected-ref", sent_ms=1000, seconds=.2)

        async with driver.engine.begin() as conn:
            await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                unit="generated-unit", kind="new_item",
                graph_id="expected-message", occurrence="", claimant="wake",
                pass_id="wake:" + "expected", state="closed", claimed=at,
                settled=at + timedelta(seconds=2)))
        closed = await driver.wait_graph_claim_closed(
            unit="generated-unit", platform="signal", conversation_id="g1",
            platform_message_id="expected-ref", sent_ms=1000, seconds=1)
        assert closed["pass_id"] == "wake:" + "expected"
    finally:
        await driver.engine.dispose()


async def test_participation_settlement_binds_the_stimulus_window_and_owner(clean_pg_url):
    """Watermark first, then the same room's exact folded window and that
    fire's own owner — never a later unrelated window or neighboring action."""
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            stimulus_id = int((await conn.execute(sa.insert(STIMULUS).values(
                unit="generated-unit", kind="message", item="m", ref="r",
                platform="signal", conversation_id="g1", at_ms=1,
            ).returning(STIMULUS.c.id))).scalar_one())
            await conn.execute(sa.insert(COGNITION_WAKE).values(
                unit="generated-unit", mode="live", reason="settled",
                from_stimulus_id=0, through_stimulus_id=stimulus_id,
                stimulus_count=1, eligible_count=1, at_ms=2, tracked=0,
            ))
            candidate = await _work(
                conn, kind="participation",
                result={"candidate": {"noted_ms": 900, "folded_ms": 1000}})
            foreign = await _work(
                conn, kind="participation_fire",
                payload={"window_end_ms": 2000}, result={"outcome": "sent"})
            correct = await _work(
                conn, kind="participation_fire", state="running",
                payload={"window_end_ms": 1000}, result={})
            await _action(conn, foreign)

        candidate_row = {"id": candidate, "platform": "signal",
                         "conversation_id": "g1",
                         "result": {"candidate": {"noted_ms": 900, "folded_ms": 1000}}}
        with pytest.raises(TimeoutError):
            await driver.wait_participation_settled(
                stimulus_id, candidate_row, seconds=.2)

        async with driver.engine.begin() as conn:
            await _action(conn, correct)
            await conn.execute(sa.update(BRIDGE_WORK).where(
                BRIDGE_WORK.c.id == correct).values(
                state="done", result={"outcome": "sent"}))
        actions = await driver.wait_participation_settled(
            stimulus_id, candidate_row, seconds=1)
        assert [a["owner_id"] for a in actions] == [f"w-{correct}"]
    finally:
        await driver.engine.dispose()
