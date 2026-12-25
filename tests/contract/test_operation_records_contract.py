"""One suite, two `OperationRecords`: a bridge's rows of `bridge_action` in Postgres, and the file
of a process without a database. A send stands for every operation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationOutcome,
    OperationRequest,
    ReadOutcome,
    ReadRequest,
    ServiceRegistration,
)
from nora.domain.operation_records import Ended, OperationRecords
from nora.infra.operation_records import FileOperationRecords
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_ACTION, MESSAGES
from nora.platform.bridge.contract import Send
from nora.platform.bridge.operations import BridgeActionRecords
from nora.platform.bridge.service import ActionReply, DurableActionService

O = OperationOutcome  # noqa: E741
ROOM = "room-1"


def _caller(name: str = "nora") -> Caller:
    return Caller(kind=CallerKind.SERVICE, service=ServiceRegistration(
        name=name, contracts=frozenset({ContractName.PLATFORM})))


async def _nobody(_action: Any) -> ActionReply:
    raise AssertionError("the effect comes with the operation")


def over_bridge_action(engine: Any) -> BridgeActionRecords:
    """The records of the made-up bridge, from an engine alone."""
    return BridgeActionRecords(DurableActionService(
        store=SqlBridgeStore(engine), platform="signal", account_key="acct",
        execute=_nobody, receipt_intents=frozenset), source="test")


async def pending_line(engine: Any, room: str = ROOM) -> str:
    """A line Nora wrote down before it is sent: what a `live_invocation` acts for."""
    async with engine.begin() as conn:
        return str((await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id=room, conversation_type="group",
            sender_id="nora", ts=1, body="pending", is_nora=1, delivery_status="pending",
            raw_json=json.dumps({"tag_id": "t-1"})).returning(MESSAGES.c.id))).scalar_one())


class Kept:
    """One kept record: `open` is what a process that starts finds."""

    def __init__(self, open_: Callable[[], OperationRecords], line: str) -> None:
        self.open, self.line = open_, line

    def ask(self, identity: str, *, text: str = "hello", who: str = "nora") -> OperationRequest:
        return OperationRequest(caller=_caller(who), payload=Send.model_validate({
            "id": identity, "kind": "send", "subject": ROOM, "text": text, "direct": False,
            "authority": {"kind": "live_invocation", "id": self.line}}))


@pytest.fixture(params=["bridge_action", "file"])
def database(request: pytest.FixtureRequest) -> str | None:
    """The database of the one that has one."""
    return request.getfixturevalue("clean_pg_url") if request.param == "bridge_action" else None


@pytest.fixture
async def kept(database: str | None, tmp_path: Path) -> Any:
    if database is None:
        yield Kept(lambda: FileOperationRecords(
            tmp_path / "operations", source="test", keep=timedelta(days=1)), "1")
        return
    engine = create_sql_engine(database)
    yield Kept(lambda: over_bridge_action(engine), await pending_line(engine))
    await engine.dispose()


class Outside:
    """What an effect reaches: it counts, and may refuse, break or wait."""

    def __init__(self, ended: Ended | None = None, *, breaks: bool = False) -> None:
        self.done, self._ended, self._breaks = 0, ended or Ended(O.COMPLETE), breaks
        self.reached, self.go_on = asyncio.Event(), asyncio.Event()
        self.go_on.set()

    async def __call__(self, _request: OperationRequest) -> Ended:
        self.done += 1
        self.reached.set()
        await self.go_on.wait()
        if self._breaks:
            raise ConnectionResetError("the answer was lost")
        return self._ended


async def _standing(records: OperationRecords, identity: str, who: str = "nora") -> Any:
    read = await records.get(ReadRequest(caller=_caller(who), item_id=identity))
    return None if read.outcome is ReadOutcome.NOTHING_FOUND else read.payload


async def _soon(asked: Awaitable[Any]) -> Any:
    return await asyncio.wait_for(asked, 10)


@pytest.mark.parametrize("ended", [
    Ended(O.COMPLETE, said={"messages": ["m-1", "m-2"]}),
    Ended(O.REJECTED, "rate_limited"), Ended(O.UNSUPPORTED, "unsupported")])
async def test_a_repeat_answers_as_the_first_did_also_after_a_restart(
    kept: Kept, ended: Ended,
) -> None:
    outside, identity = Outside(ended), str(uuid4())
    first = await kept.open().submit(kept.ask(identity), effect=outside)

    again = await kept.open().submit(kept.ask(identity), effect=outside)

    assert (first.outcome, first.payload) == (again.outcome, again.payload)
    assert first.outcome is ended.outcome and first.payload["reason"] == ended.reason
    assert list(first.payload.get("messages", ())) == list(ended.said.get("messages", ()))
    assert await _standing(kept.open(), identity) == first.payload
    assert outside.done == 1


async def test_one_begun_without_an_end_is_uncertain_and_never_done_again(kept: Kept) -> None:
    stopped, identity = Outside(), str(uuid4())
    stopped.go_on.clear()
    process = asyncio.create_task(kept.open().submit(kept.ask(identity), effect=stopped))
    await _soon(stopped.reached.wait())  # it is written down: another process finds it
    after, outside = kept.open(), Outside()

    answer = await after.submit(kept.ask(identity), effect=outside)

    assert (answer.outcome, answer.payload) == (O.UNCERTAIN, None)
    assert (await _standing(after, identity))["outcome"] == "uncertain"
    assert outside.done == 0
    process.cancel()
    await asyncio.gather(process, return_exceptions=True)


async def test_an_effect_that_broke_may_have_happened(kept: Kept) -> None:
    outside, identity, records = Outside(breaks=True), str(uuid4()), kept.open()

    answers = [await records.submit(kept.ask(identity), effect=outside) for _ in range(2)]

    assert [answer.outcome for answer in answers] == [O.UNCERTAIN, O.UNCERTAIN]
    assert outside.done == 1


async def test_a_repeat_while_it_is_under_way_is_pending(kept: Kept) -> None:
    outside, identity, records = Outside(), str(uuid4()), kept.open()
    outside.go_on.clear()
    first = asyncio.create_task(records.submit(kept.ask(identity), effect=outside))
    await _soon(outside.reached.wait())

    again = await _soon(records.submit(kept.ask(identity), effect=outside))
    assert (again.outcome, (await _standing(records, identity))["outcome"]) == (
        O.PENDING, "pending")

    outside.go_on.set()
    assert (await first).outcome is O.COMPLETE
    assert (await _standing(records, identity))["outcome"] == "complete"
    assert outside.done == 1


async def test_ten_at_once_are_done_once_and_nobody_is_told_it_is_lost(kept: Kept) -> None:
    outside, identity, records = Outside(), str(uuid4()), kept.open()

    answers = await _soon(asyncio.gather(*(
        records.submit(kept.ask(identity), effect=outside) for _ in range(10))))

    assert outside.done == 1
    assert {answer.outcome for answer in answers} <= {O.COMPLETE, O.PENDING}


async def test_another_effect_under_one_identity_is_refused_and_changes_nothing(
    kept: Kept,
) -> None:
    outside, identity, records = Outside(), str(uuid4()), kept.open()
    await records.submit(kept.ask(identity), effect=outside)
    before = await _standing(records, identity)

    refused = await records.submit(kept.ask(identity, text="other"), effect=outside)

    assert (refused.outcome, refused.payload["reason"]) == (O.REJECTED, "operation_conflict")
    assert await _standing(records, identity) == before
    assert outside.done == 1


async def test_an_identity_is_its_callers_alone(kept: Kept) -> None:
    outside, identity, records = Outside(), str(uuid4()), kept.open()
    await records.submit(kept.ask(identity), effect=outside)

    assert await _standing(records, identity, who="other") is None
    await records.submit(kept.ask(identity, who="other"), effect=outside)
    assert outside.done == 2


# What the rows of a bridge hold besides.


async def _over_rows(engine: Any) -> tuple[BridgeActionRecords, Kept]:
    records = over_bridge_action(engine)
    return records, Kept(lambda: records, await pending_line(engine))


@pytest.fixture
async def engine(clean_pg_url: str) -> Any:
    made = create_sql_engine(clean_pg_url)
    yield made
    await made.dispose()


async def test_nothing_is_done_for_work_that_nora_did_not_write_down(engine: Any) -> None:
    records, kept = await _over_rows(engine)
    kept.line = "999999"
    outside = Outside()

    answer = await records.submit(kept.ask("a-1"), effect=outside)

    assert (answer.outcome, answer.payload["reason"]) == (O.DENIED, "not_authorised")
    assert outside.done == 0 and await _standing(records, "a-1") is None


async def test_what_was_done_stands_after_the_line_it_was_done_for_is_settled(
    engine: Any,
) -> None:
    records, kept = await _over_rows(engine)
    outside = Outside(Ended(O.COMPLETE, said={"messages": ["m-1"]}))
    first = await records.submit(kept.ask("a-1"), effect=outside)
    async with engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).values(delivery_status="sent"))

    again = await records.submit(kept.ask("a-1"), effect=outside)

    assert (again.outcome, again.payload) == (O.COMPLETE, first.payload)
    assert outside.done == 1


async def test_a_row_of_the_release_before_is_the_same_act_and_is_read_back(engine: Any) -> None:
    """The words an earlier bridge wrote: `request` as its client sent it."""
    records, kept = await _over_rows(engine)
    asked, outside = kept.ask("w-1:send:0"), Outside()
    before = {"target": {"kind": "group", "id": ROOM, "thread": ""}, "text": "hello",
              "mentions": [], "styles": [], "preview": None, "attachments": [], "quote": None}
    store = SqlBridgeStore(engine)
    async with engine.begin() as conn:
        verdict, _row = await store.reserve_action(
            conn, action_id="w-1:send:0", platform="signal", account_key="acct",
            owner_kind="live_invocation", owner_id=kept.line, owner_generation=None, op="send",
            request=before, message_id=int(kept.line))
        assert verdict == "execute"
        await store.action_state(conn, "w-1:send:0", "confirmed", platform_ms=1_700_000_000_123,
                                 platform_ref="m-9")

    answer = await records.submit(asked, effect=outside)

    assert (answer.outcome, answer.payload["messages"]) == (O.COMPLETE, ["m-9"])
    assert answer.payload["sent_at"].isoformat() == "2023-11-14T22:13:20.123000+00:00"
    assert outside.done == 0


async def test_a_receipt_of_the_bridges_own_is_nobodys_to_read(engine: Any) -> None:
    records, _kept = await _over_rows(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(BRIDGE_ACTION).values(
            action_id="receipt:e-1", platform="signal", account_key="acct",
            owner_kind="event_receipt", owner_id="e-1", op="react", request={}, request_hash="h",
            state="confirmed"))

    assert await _standing(records, "receipt:e-1") is None


async def test_nothing_is_done_while_the_ledger_is_away(engine: Any) -> None:
    records, kept = await _over_rows(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE bridge_action RENAME TO gone"))
    outside = Outside()

    answer = await records.submit(kept.ask("a-1"), effect=outside)

    assert answer.outcome is O.UNAVAILABLE and outside.done == 0
