"""`management` `usage` and `passes` at the public door over the record in Postgres: who is told,
what is summed and priced, and that nothing of a private room is among it."""

from __future__ import annotations

import functools
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

import nora.memory as memory
from nora.app.api import build_public_door, public_routes
from nora.app.settings_api import manages_settings
from nora.app.usage_api import UsageReads, usage_routes
from nora.domain.access_contract import Action
from nora.domain.resource_registry import INSTANCE
from nora.domain.usage import ModelCall
from nora.infra.list_prices import Price
from nora.infra.sql import usage as usage_store
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.prices import SqlPrices
from nora.infra.sql.schema_usage import MODEL_CALL, MODEL_PRICE
from nora.infra.sql.usage import KEPT, CallRow, SqlUsage
from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome
from nora.people import read_by_management
from nora.persons import Persons
from nora.policy import Policy
from tests.infra.test_usage_record import a_pass
from tests.web.test_management_reach_api import ADMINS, World, _allow, _h, _seeded

NOW = datetime(2026, 11, 20, 4, tzinfo=UTC)
USAGE = "/v1/management/usage?month=2026-10"
PASSES = "/v1/management/passes"
COUNTS = "/v1/management/pass-counts"
CALL = ModelCall(datetime(2026, 10, 5, 4, tzinfo=UTC), "talking", "big", 2000, "ok",
                 1_000_000, 400_000, 10_000)


@dataclass
class Door:
    client: Any
    engine: Any
    record: SqlUsage

    async def get(self, path: str, person: str = "unitadmin") -> dict[str, Any]:
        response = await self.client.get(path, headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body

    async def items(self, path: str) -> list[dict[str, Any]]:
        body = await self.get(path)
        assert body["outcome"] == "ok", body
        found: list[dict[str, Any]] = body["payload"]["items"]
        return found


@pytest.fixture
async def world(tmp_path: Path) -> World:
    world = await _seeded(tmp_path)
    await world.add(_allow("unitadmin", Action.MANAGE_SETTINGS, INSTANCE))
    return world


@pytest.fixture
def clock() -> Any:
    return SimpleNamespace(now=NOW)


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, world: World, clock: Any,
) -> AsyncIterator[Door]:
    """The routes for whoever may manage settings."""
    engine = create_sql_engine(clean_pg_url)
    engine.update_execution_options(item_registration=SqlItemRegistration(
        RegistrationScope(Policy(()), Persons({}, {})),
        SimpleNamespace(current=dict)))  # type: ignore[arg-type]
    record = SqlUsage(engine)
    reads = UsageReads(record, "Asia/Hong_Kong", str.title, clock=lambda: clock.now)
    client = await aiohttp_client(build_public_door(
        routes=usage_routes(reads, by_management=functools.partial(
            read_by_management, topology=world.topology, authority=world.authority,
            manages=manages_settings)),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    try:
        yield Door(client, engine, record)
    finally:
        await engine.dispose()


def row(
    unit: str | None = "family", pass_id: str | None = None, occasion: str | None = None,
    **of_call: Any,
) -> CallRow:
    return CallRow(replace(CALL, **of_call), unit, pass_id, occasion)


def costing(model: str, amount: int) -> Price:
    return Price(model, "USD", Decimal(amount), Decimal(amount) / 10, Decimal(amount) * 5)


async def price(door: Door, model: str, amount: int, since: datetime) -> None:
    await SqlPrices(door.engine).change_price(
        model, costing(model, amount), since=since, operation_id=f"generated:{uuid4()}",
        actor=None, exactly=True)


def usd(amount: str, *, listed: bool) -> dict[str, Any]:
    return {"currency": "USD", "amount": amount, "list_price": listed}


async def did(
    door: Door, id_: str, at: datetime, how: str = "done", *, occasion: Any = "called",
    unit: str = "family", seconds: float = 2, outcome: Any = "ok",
) -> None:
    """One pass as it stands in the records: its call, and what it left behind."""
    await door.record.add_calls([row(
        unit, id_, occasion, at=at, duration_ms=int(seconds * 1000), outcome=outcome)])
    context = replace(a_pass(id_, occasion=occasion), unit=unit)
    authority = ActAuthority(unit, room=context.room, pass_context=context)
    acts = memory.wire.act_envelope(door.engine)
    verdicts: dict[str, Any] = {"done": "done", "lost": "failed", "unsure": "uncertain"}
    if how in verdicts:
        async def _send() -> None:
            return None

        await acts.perform(
            Act(ActIdentity("message.send", id_, 0), "delivery", "signal:room", authority,
                "unknown"), _send, lambda _: Outcome(verdicts[how]))
    elif how == "silent":
        await acts.record_silence(authority)


async def test_a_month_is_told_by_what_is_asked_with_the_price_of_each_time(door):
    await price(door, "big", 10, CALL.at - timedelta(days=1))
    await price(door, "big", 20, CALL.at + timedelta(days=1))
    await door.record.add_calls([
        row(), row(at=CALL.at + timedelta(days=2)), row("north", outcome="failed"),
        row(model="small", job="looking", input_tokens=None, cached_tokens=None,
            output_tokens=None)])
    big, small = await door.items(USAGE)
    assert (big["value"], big["calls"], big["failed_calls"], big["input_tokens"]) == (
        "big", 3, 1, 3_000_000)
    # 600 000 input at 10, 400 000 cached at 1, 10 000 output at 50; the later one at twice that.
    assert big["costs"] == [usd("27.6", listed=False)]
    assert (small["calls_without_tokens"], small["calls_without_price"], small["costs"]) == (
        1, 1, [])
    for by, values in (("day", ["2026-10-05", "2026-10-07"]), ("unit", ["family", "north"]),
                       ("job", ["looking", "talking"])):
        assert [item["value"] for item in await door.items(f"{USAGE}&grouping={by}")] == values
    assert [item["calls"] for item in await door.items(f"{USAGE}&unit=north")] == [1]


async def test_a_call_is_told_and_priced_by_the_model_that_answered(door):
    await door.record.add_listed([costing("real", 10), costing("alias", 99)])
    await door.record.add_calls([
        row(model="alias", served_model="maker/Real-2026-01-02"), row(model="alias"),
        row(model="alias", served_model="unheard-of")])
    alias, real, unheard = await door.items(USAGE)
    assert [item["value"] for item in (alias, real, unheard)] == [
        "alias", "maker/Real-2026-01-02", "unheard-of"]
    assert real["costs"] == [usd("6.9", listed=True)]
    assert [item["calls_without_served_model"] for item in (alias, real)] == [1, 0]
    # What answered is known and has no price: the name asked for would tell another's.
    assert (unheard["costs"], unheard["calls_without_price"]) == ([], 1)


async def test_a_new_list_price_leaves_past_costs_and_what_is_set_wins_over_it(door):
    async def costs() -> list[dict[str, Any]]:
        [item] = await door.items(USAGE)
        found: list[dict[str, Any]] = item["costs"]
        return found

    await door.record.add_calls([row(model="m")])
    assert await door.record.add_listed([costing("m", 10)]) == 1
    assert await costs() == [usd("6.9", listed=True)]  # the first price holds before it as well
    assert await door.record.add_listed([costing("m", 10)]) == 0
    assert await door.record.add_listed([costing("m", 20)]) == 1
    assert await costs() == [usd("6.9", listed=True)]
    async with door.engine.begin() as conn:  # both prices hold at the call, the listed one newer
        await conn.execute(sa.update(MODEL_PRICE).where(
            MODEL_PRICE.c.input_per_million == 10).values(valid_from=CALL.at - timedelta(hours=1)))
    await price(door, "m", 0, CALL.at - timedelta(days=1))
    assert await costs() == [usd("0", listed=False)]  # nothing is a price, not the lack of one
    done = await SqlPrices(door.engine).change_price(
        "m", None, operation_id="generated:back", actor=None)
    assert done.refused is None
    assert await costs() == [usd("6.9", listed=True)]
    await price(door, "m", 0, CALL.at + timedelta(hours=1))  # it did not hold yet
    assert await costs() == [usd("6.9", listed=True)]
    await door.record.add_calls([row(model="m", at=CALL.at + timedelta(hours=2))])
    assert await costs() == [usd("0", listed=False), usd("6.9", listed=True)]


async def test_what_is_set_from_a_time_prices_nothing_before_it(door):
    await price(door, "m", 10, CALL.at + timedelta(hours=1))
    await door.record.add_calls([row(model="m"), row(model="m", at=CALL.at + timedelta(hours=1))])
    [item] = await door.items(USAGE)
    assert (item["costs"], item["calls_without_price"]) == ([usd("6.9", listed=False)], 1)
    for name, met in (("m", True), ("maker/m", False), ("m-2026-01-01", True), ("n", False)):
        assert await SqlPrices(door.engine).meets_a_call(name) is met, name


async def test_a_day_begins_where_nora_is(door):
    await door.record.add_calls([row(at=datetime(2026, 9, 30, 16, tzinfo=UTC)),
                           row(at=datetime(2026, 9, 30, 15, 59, tzinfo=UTC))])
    assert [item["value"] for item in await door.items(f"{USAGE}&grouping=day")] == ["2026-10-01"]


async def test_private_rooms_are_one_sum_for_a_month_that_is_over(door):
    await door.record.add_calls([
        row(), row(None), row(None, model="small", at=CALL.at + timedelta(days=3)),
        row(None, at=NOW - timedelta(days=1))])
    for by in ("day", "unit", "job", "model"):
        [ours, rest] = await door.items(f"{USAGE}&grouping={by}")
        assert ours["calls"] == 1
        assert (rest["value"], rest["name"], rest["calls"]) == (None, None, 2)
    assert [item["calls"] for item in await door.items(f"{USAGE}&unit=family")] == [1]
    running = await door.get("/v1/management/usage?month=2026-11")
    assert (running["payload"]["items"], running["payload"]["complete"]) == ([], False)


async def test_a_pass_is_told_without_its_words(door):
    await door.record.add_calls([
        row("family", "p1", "called", duration_ms=1500),
        row("family", "p1", at=CALL.at + timedelta(seconds=3), model="small",
            served_model="small-1", output_tokens=None),
        row("family", "p1", job="helping", at=CALL.at + timedelta(hours=1)),
        row(None, None)])
    acts = memory.wire.act_envelope(door.engine)
    context = a_pass()
    authority = ActAuthority("family", room=context.room, pass_context=context)
    for ordinal in range(2):
        await acts.record_tool(authority, ordinal, {
            "name": "web_search", "input": {"query": "SECRET"}}, "success", [{"text": "SECRET"}])
    sent = Act(ActIdentity("message.send", "p1", 0), "delivery", "signal:room", authority,
               "unknown")

    async def _send() -> str:
        return "SECRET"

    await acts.perform(sent, _send, lambda _: Outcome("done"))
    [told] = await door.items(PASSES)
    assert "SECRET" not in json.dumps(told)
    assert told == {
        "id": "p1", "began_at": told["began_at"], "seconds": 5.0, "unit": "family",
        "unit_name": "Family", "occasion": "called", "rule": None, "outcome": "done",
        "reason": None, "woken_by": None, "taken_up_again": None,
        "looked_at": [{"kind": "web", "count": 2}], "kept": {"claims": 0, "intentions": 0},
        "kind": "answer", "models": [
            {"name": "big", "served_model": None, "calls": 2,
             "input_tokens": 2_000_000, "output_tokens": 20_000},
            {"name": "small", "served_model": "small-1", "calls": 1,
             "input_tokens": 1_000_000, "output_tokens": None}],
        "tools": ["web_search"], "sent": "arrived", "trace_id": None}


async def test_passes_are_given_page_by_page_the_latest_first(door):
    await door.record.add_calls([
        row(unit, f"p{n}", at=CALL.at + timedelta(minutes=n // 2))
        for n, unit in enumerate(("family", "north", "family", "family", "north"))])
    seen, path = [], f"{PASSES}?limit=2"
    cursor = ""
    while cursor is not None:
        body = await door.get(path + (f"&cursor={cursor}" if cursor else ""))
        seen += [item["id"] for item in body["payload"]["items"]]
        cursor = body["payload"]["next_cursor"]
    assert seen == ["p4", "p3", "p2", "p1", "p0"]
    assert [item["id"] for item in await door.items(f"{PASSES}?unit=north")] == ["p4", "p1"]


async def test_the_private_sum_is_told_only_while_it_can_neither_grow_nor_shrink(door, clock):
    await door.record.add_calls([row(None)])
    began, over = (datetime(2026, month, 1, tzinfo=UTC) - timedelta(hours=8)
                   for month in (10, 11))
    for now, told in ((over + timedelta(hours=1), False), (over + timedelta(days=1), True),
                      (began + KEPT - timedelta(days=1), True),
                      (began + KEPT - timedelta(hours=1), False)):
        clock.now = now
        payload = (await door.get(USAGE))["payload"]
        assert (len(payload["items"]), payload["complete"]) == (int(told), told), now


async def test_the_last_days_are_told_in_place_of_a_month(door):
    today = datetime(2026, 11, 19, 16, tzinfo=UTC)  # midnight where Nora is
    ago = [row(at=today - timedelta(days=n, seconds=late)) for n, late in (
        (0, 0), (13, 0), (13, 1), (27, 0), (27, 1))]
    await door.record.add_calls([*ago, row("north", at=today), row(None, at=today)])
    asked = "/v1/management/usage?days=14"
    for by, told in (("model", {"big": 3}), ("job", {"talking": 3}),
                     ("unit", {"family": 2, "north": 1}),
                     ("day", {"2026-10-24": 1, "2026-11-06": 1, "2026-11-07": 1, "2026-11-20": 2})):
        payload = (await door.get(f"{asked}&grouping={by}"))["payload"]
        assert {item["value"]: item["calls"] for item in payload["items"]} == told, by
        assert (payload["complete"], payload["items"][0]["month"], payload["items"][0]["days"]) == (
            False, None, 14)
    [north] = await door.items(f"{asked}&unit=north")
    assert (north["id"], north["calls"]) == ("14/model/big", 1)
    for wrong in ("", "?days=14&month=2026-11", "?days=7"):
        refused = await door.client.get(f"/v1/management/usage{wrong}", headers=_h("unitadmin"))
        assert refused.status == 400, wrong


async def test_private_calls_move_nothing_that_is_told_before_their_month_is_over(door):
    """Neither an answer nor a cursor: their number and time would show between two of them."""
    now = NOW - timedelta(days=1)

    async def told(passes: int) -> list[Any]:
        found = [await door.get(f"/v1/management/usage?month=2026-11&grouping={by}")
                 for by in ("day", "unit", "job", "model")]
        cursor = ""
        for _ in range(passes):
            page = await door.get(f"{PASSES}?limit=1{cursor}")
            found.append(page)
            cursor = f"&cursor={page['payload']['next_cursor']}"
        found += [await door.get(f"{COUNTS}?days={days}") for days in (14, 30)]
        found += [await door.get(f"/v1/management/usage?days={days}&grouping={by}")
                  for days in (14, 30) for by in ("day", "unit", "job", "model")]
        return [(body["outcome"], body["payload"]) for body in found]

    async def fill(private: int) -> list[Any]:
        async with door.engine.begin() as conn:
            await conn.execute(sa.delete(MODEL_CALL))
        for n in range(3):
            await door.record.add_calls([row(pass_id=f"p{n}", at=now + timedelta(minutes=n))])
            for _ in range(private):
                await door.record.add_calls([row(None, at=now + timedelta(minutes=n, seconds=9))])
        return await told(3)

    assert await fill(0) == await fill(4)


async def test_passes_are_narrowed_by_kind_outcome_and_day_and_the_cursor_holds_them(door):
    day = datetime(2026, 11, 10, 16, tzinfo=UTC)  # midnight where Nora is
    await did(door, "before", day - timedelta(minutes=1))
    await did(door, "first", day)
    await did(door, "quiet", day + timedelta(hours=1), "silent")
    await did(door, "hers", day + timedelta(hours=2), occasion="proactive")
    await did(door, "broke", day + timedelta(hours=3), "nothing", outcome="failed")
    await did(door, "woke", day + timedelta(hours=4), "nothing", occasion="review")
    await did(door, "last", day + timedelta(hours=5))

    async def ids(asked: str) -> list[str]:
        return [item["id"] for item in await door.items(f"{PASSES}?{asked}")]

    assert await ids("kind=answer") == ["last", "broke", "quiet", "first", "before"]
    assert await ids("kind=own") == ["hers"]
    assert await ids("kind=reflection&outcome=done") == ["woke"]
    assert await ids("outcome=failed") == ["broke"]
    assert await ids("kind=answer&outcome=done&date=2026-11-11") == ["last", "first"]
    assert await ids("date=2026-11-10") == ["before"]
    page = (await door.get(f"{PASSES}?kind=answer&limit=3"))["payload"]
    cursor = page["next_cursor"]
    assert await ids(f"kind=answer&limit=3&cursor={cursor}") == ["first", "before"]
    refused = await door.client.get(f"{PASSES}?cursor={cursor}", headers=_h("unitadmin"))
    assert refused.status == 400


async def test_a_long_look_for_few_passes_ends_and_says_where_to_go_on(door, monkeypatch):
    monkeypatch.setattr(usage_store, "_MOST_LOOKED", 3)
    await did(door, "quiet", CALL.at, "silent")
    await door.record.add_calls([
        row(pass_id=f"p{n}", at=CALL.at + timedelta(minutes=n + 1)) for n in range(4)])
    pages, cursor = [], ""
    while cursor is not None:
        asked = f"{PASSES}?outcome=silent" + (cursor and f"&cursor={cursor}")
        body = (await door.get(asked))["payload"]
        pages.append([item["id"] for item in body["items"]])
        cursor = body["next_cursor"]
    assert pages == [[], ["quiet"]]


async def test_a_pass_of_which_nothing_arrived_failed_and_an_uncertain_one_is_done(door):
    for how, occasion in (("lost", "called"), ("lost", "proactive"), ("unsure", "called")):
        await did(door, f"{how}-{occasion}", NOW, how, occasion=occasion)
    assert {item["id"]: (item["outcome"], item["sent"]) for item in await door.items(PASSES)} == {
        "lost-called": ("failed", "not_arrived"), "lost-proactive": ("failed", "not_arrived"),
        "unsure-called": ("done", "uncertain")}
    [told] = await door.items(COUNTS)
    [today] = told["days"]
    assert (today["answered"], today["own"], today["failed"]) == (1, 0, 2)


async def test_a_pass_at_midnight_is_of_the_day_that_begins(door):
    first = datetime(2026, 11, 6, 16, tzinfo=UTC)  # of the days asked for, where Nora is
    await did(door, "at", first)
    await did(door, "just before", first - timedelta(microseconds=1))
    await did(door, "unended", first - timedelta(hours=1), "nothing")
    [told] = await door.items(COUNTS)
    assert {day["date"]: day["answered"] for day in told["days"] if day["answered"]} == {
        "2026-11-06": 1, "2026-11-07": 1}
    assert {hour["hour"]: hour["answered"] for hour in told["hours"] if hour["answered"]} == {0: 1}
    assert (told["uncounted"], told["uncounted_before"]) == (0, 1)
    for day, ids in (("2026-11-06", ["just before", "unended"]), ("2026-11-07", ["at"])):
        assert [item["id"] for item in await door.items(f"{PASSES}?date={day}")] == ids


async def test_what_she_did_is_counted_by_day_hour_and_unit(door):
    today = datetime(2026, 11, 20, 1, tzinfo=UTC)  # nine in the morning where Nora is
    await door.record.add_calls([row(at=today - timedelta(days=20))])  # her record begins
    await did(door, "a1", today, seconds=2)
    await did(door, "a2", today, seconds=4)
    await did(door, "a3", today - timedelta(days=13), seconds=9, unit="north")
    await did(door, "old", today - timedelta(days=14), seconds=30)
    await did(door, "quiet", today, "silent", occasion="proactive")
    await did(door, "hers", today, occasion="proactive")
    await did(door, "broke", today, "nothing", outcome="failed")
    await did(door, "woke", today + timedelta(hours=1), "nothing", occasion="review")
    await did(door, "unknown", today, "nothing")
    [told] = await door.items(f"{COUNTS}?days=14")

    def numbers(of: dict[str, Any]) -> tuple[int, ...]:
        return tuple(of[name] for name in ("answered", "reflected", "own", "silent", "failed"))

    assert [day["date"] for day in told["days"]] == [
        (date(2026, 10, 31) + timedelta(days=n)).isoformat() for n in range(21)]
    by_day = {day["date"]: (numbers(day), day["middle_seconds"]) for day in told["days"]}
    assert by_day.pop("2026-11-20") == ((2, 1, 1, 1, 1), 3.0)
    assert by_day.pop("2026-11-07") == ((1, 0, 0, 0, 0), 9.0)
    assert by_day.pop("2026-11-06") == ((1, 0, 0, 0, 0), 30.0)
    assert set(by_day.values()) == {((0,) * 5, None)}
    assert [hour["hour"] for hour in told["hours"]] == list(range(24))
    assert {hour["hour"]: numbers(hour) for hour in told["hours"] if any(numbers(hour))} == {
        9: (3, 0, 1, 1, 1), 10: (0, 1, 0, 0, 0)}
    assert [(unit["unit"], unit["unit_name"], numbers(unit)) for unit in told["units"]] == [
        ("family", "Family", (2, 1, 1, 1, 1)), ("north", "North", (1, 0, 0, 0, 0))]
    assert (told["middle_seconds"], told["middle_seconds_before"], told["uncounted"]) == (
        4.0, 30.0, 1)


async def test_a_record_that_has_not_begun_counts_nothing(door):
    await door.record.add_calls([row(None)])  # which a private room's call does not begin
    [told] = await door.items(COUNTS)
    assert (told["id"], told["days"], told["units"], told["middle_seconds"]) == ("14", [], [], None)
    assert (await door.client.get(f"{COUNTS}?days=15", headers=_h("unitadmin"))).status == 400


@pytest.mark.parametrize("path", [USAGE, PASSES, COUNTS])
async def test_everybody_else_is_told_there_is_nothing(door, path):
    await door.record.add_calls([row("family", "p1"), row(None)])
    assert (await door.get(path, "unitadmin"))["outcome"] == "ok"
    for person in ("viewer", "alice", "bob", "carol"):
        told = await door.get(path, person)
        assert (told["outcome"], told["payload"]) == ("nothing_found", None), person


async def test_no_other_management_action_opens_them(
    clean_pg_url: str, aiohttp_client: Any, world: World,
) -> None:
    """The door as it is built."""
    await world.add(_allow("members", Action.MANAGE_CREDENTIALS, INSTANCE))
    engine = create_sql_engine(clean_pg_url)
    client = await aiohttp_client(build_public_door(
        routes=public_routes(
            bindings=world.bindings, sessions=world.sessions, topology=world.topology,
            authority=world.authority,
            usage=UsageReads(SqlUsage(engine), "UTC", str)),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    for person in (*ADMINS, "members"):
        for path in (USAGE, PASSES, COUNTS):
            body = await (await client.get(path, headers=_h(person))).json()
            assert body["outcome"] == ("ok" if person == "unitadmin" else "nothing_found"), person
    await engine.dispose()


async def test_a_record_that_cannot_be_read_is_unavailable(door):
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE model_call RENAME TO model_call_away"))
    try:
        for path in (USAGE, PASSES, COUNTS):
            assert (await door.get(path))["outcome"] == "unavailable"
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE model_call_away RENAME TO model_call"))
