"""Owner-bound settlement for the live front door."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    BRIDGE_ACTION,
    BRIDGE_WORK,
)
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey import JourneyDriver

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
            first = await _work(conn, result={"disposition": "message_send"})
            second = await _work(conn, result={"disposition": "message_send"})
            await _action(conn, first)

        first_actions = await driver.wait_turn_settled({"id": first}, seconds=60)
        assert [a["owner_id"] for a in first_actions] == [f"w-{first}"]
        with pytest.raises(EvidenceError, match="without owned action evidence"):
            await driver.wait_turn_settled({"id": second}, seconds=60)
    finally:
        await driver.engine.dispose()


async def test_typed_non_delivery_settles_with_no_action(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            silent = await _work(conn, result={"disposition": "silent"})
            skipped = await _work(conn, state="intentional_skip",
                                  result={"admission": "rejected"})
        assert await driver.wait_turn_settled({"id": silent}, seconds=60) == []
        assert await driver.wait_turn_settled({"id": skipped}, seconds=60) == []
    finally:
        await driver.engine.dispose()


async def test_a_terminal_send_without_owned_action_is_an_error(clean_pg_url):
    driver = _driver(clean_pg_url)
    try:
        async with driver.engine.begin() as conn:
            foreign = await _work(conn, result={"disposition": "message_send"})
            missing = await _work(conn, result={"disposition": "message_send"})
            await _action(conn, foreign)
        with pytest.raises(EvidenceError, match="without owned action evidence"):
            await driver.wait_turn_settled({"id": missing}, seconds=60)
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
        assert await driver.wait_turn_settled(ctx, seconds=60) == []
    finally:
        await driver.engine.dispose()


