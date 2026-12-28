"""`management` `prices` with `set_price` and `unset_price` at the public door over Postgres: what
each model costs, who may set it, what a change does to the cost of calls, and that nobody undoes
another's change unknowingly."""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app import price_cli
from nora.app.api import build_public_door
from nora.app.prices_api import DoorPrices, price_operations_route, prices_route
from nora.app.settings_api import (
    DoorSettings,
    manages_settings,
    settings_routes,
    told_changes,
)
from nora.app.usage_api import UsageReads, usage_routes
from nora.domain.access_contract import Action
from nora.domain.api import FreshProofStep, MissingProof, ProofWay
from nora.domain.resource_registry import INSTANCE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.prices import SqlPrices
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.infra.sql.schema_usage import MODEL_PRICE
from nora.infra.sql.setting_reads import SqlSettingReads
from nora.infra.sql.usage import SqlUsage
from nora.music.wire import person_names
from nora.people import read_by_management
from tests.infra.test_usage_door import CALL, USAGE, costing, row, usd
from tests.web.test_management_reach_api import ADMINS, World, _allow, _h, _seeded

PRICES = "/v1/management/prices"
CHANGES = "/v1/management/configuration-changes"
OPERATIONS = "/v1/management/operations"


def rates(amount: str) -> dict[str, str]:
    return {"currency": "USD", "input": amount, "cached": amount, "output": amount}


@dataclass
class Door:
    client: Any
    engine: Any
    record: SqlUsage
    world: World
    may: dict[str, bool] = field(default_factory=lambda: {"fresh": True, "still": True})

    async def get(self, path: str, person: str = "unitadmin") -> dict[str, Any]:
        body: dict[str, Any] = await (await self.client.get(path, headers=_h(person))).json()
        return body

    async def items(self, path: str = PRICES, person: str = "unitadmin") -> list[dict[str, Any]]:
        body = await self.get(path, person)
        assert body["outcome"] == "ok", body
        found: list[dict[str, Any]] = body["payload"]["items"]
        return found

    async def price(self, model: str) -> dict[str, Any]:
        return next(item for item in await self.items() if item["id"] == model)

    async def ask(self, model: str, person: str = "unitadmin", **of: Any) -> dict[str, Any]:
        body = {"id": str(uuid.uuid4()), "subject": model,
                "kind": "set_price" if "price" in of else "unset_price", **of}
        response = await self.client.post(OPERATIONS, headers=_h(person), json=body)
        return {"status": response.status, **await response.json()}

    async def set(
        self, model: str, amount: str, applies: str = "every_call", person: str = "unitadmin",
    ) -> dict[str, Any]:
        """By somebody who just looked."""
        known = {item["id"]: item["revision"] for item in await self.items()}
        said = await self.ask(model, person, price=rates(amount), applies=applies,
                              revision=known[model])
        assert said["outcome"] == "complete", said
        return said

    async def costs(self) -> list[dict[str, Any]]:
        return [cost for item in await self.items(USAGE) for cost in item["costs"]]

    async def held(self) -> list[Any]:
        async with self.engine.connect() as conn:
            return [tuple(one) for table in (MODEL_PRICE, MANAGED_OPERATION)
                    for one in await conn.execute(
                        sa.select(*table.c).order_by(*table.primary_key))]


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path,
) -> AsyncIterator[Door]:
    world = await _seeded(tmp_path)
    await world.add(*(_allow(person, Action.MANAGE_SETTINGS, INSTANCE)
                      for person in ("unitadmin", "wsadmin")))
    engine = create_sql_engine(clean_pg_url)
    record = SqlUsage(engine)
    theirs = functools.partial(read_by_management, topology=world.topology,
                               authority=world.authority, manages=manages_settings)
    names = person_names(world.bindings.person)
    unused: Any = None
    made = Door(None, engine, record, world)

    async def _still(caller: Any, read: Callable[[bool], Awaitable[Any]]) -> Any:
        return await theirs(caller, read if made.may["still"] else lambda _: read(False))

    async def _missing(_caller: Any) -> MissingProof | None:
        made.may["still"] = not made.may.get("taken_meanwhile")
        return None if made.may["fresh"] else MissingProof(
            FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    prices = DoorPrices(SqlPrices(engine), names)
    made.client = await aiohttp_client(build_public_door(
        routes=(
            prices_route(prices, by_management=theirs),
            *usage_routes(UsageReads(record, "UTC", str), by_management=theirs),
            *settings_routes(DoorSettings(
                unused, SqlSettingReads(engine), unused, names), by_management=theirs,
                by_changes=functools.partial(
                    read_by_management, topology=world.topology, authority=world.authority,
                    manages=told_changes))),
        operations=(price_operations_route(prices, by_management=_still, fresh_proof=_missing),),
        metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    try:
        yield made
    finally:
        await engine.dispose()


async def test_each_model_that_answered_is_told_with_its_list_price_and_its_own(door):
    await door.record.add_listed([costing("big", 10), costing("never-used", 3)])
    await door.record.add_calls([
        row(model="alias", served_model="maker/big-2026-01-01"), row(model="unlisted"),
        row(None, model="in-private")])
    [big, unlisted] = await door.items()
    listed = {"currency": "USD", "input": "10", "cached": "1", "output": "50"}
    assert (big["id"], big["price"], big["listed"], big["list_price"], big["own"]) == (
        "maker/big-2026-01-01", listed, listed, True, [])
    assert (unlisted["id"], unlisted["price"], unlisted["listed"], unlisted["list_price"]) == (
        "unlisted", None, None, None)

    await door.set("maker/big-2026-01-01", "2.50")
    big = await door.price("maker/big-2026-01-01")
    assert (big["price"], big["listed"], big["list_price"]) == (rates("2.5"), listed, False)
    [own] = big["own"]
    assert (own["price"], own["since"], own["set_by"]) == (
        rates("2.5"), None, {"id": "unitadmin", "name": "Unitadmin"})
    assert datetime.now(UTC) - datetime.fromisoformat(own["set_at"]) < timedelta(minutes=1)


async def test_a_model_that_private_rooms_alone_used_is_not_told_yet_can_be_priced(door):
    await door.record.add_calls([row(None, model="in-private")])
    assert await door.items() == []
    await door.record.add_calls([row(model="shown")])
    nothing_set = (await door.price("shown"))["revision"]
    said = await door.ask("in-private", price=rates("1"), applies="every_call",
                          revision=nothing_set)
    # The same answer as for any other name, so it doesn't tell whether that was used.
    other = await door.ask("nowhere-used", price=rates("1"), applies="every_call",
                           revision=nothing_set)
    for one in (said, other):
        assert (one["outcome"], one["payload"]["reason"]) == ("complete", None)
    assert [item["id"] for item in await door.items()] == ["in-private", "nowhere-used", "shown"]


async def test_a_price_from_now_on_leaves_calls_of_before_and_one_for_every_call_does_not(door):
    await door.record.add_listed([costing("m", 10)])
    await door.record.add_calls([row(model="m")])
    before = [usd("6.9", listed=True)]
    assert await door.costs() == before
    await door.set("m", "0", "from_now")
    assert await door.costs() == before
    [own] = (await door.price("m"))["own"]
    assert datetime.now(UTC) - datetime.fromisoformat(own["since"]) < timedelta(minutes=1)

    await door.set("m", "0")  # a flat plan, and also for what was used before
    assert await door.costs() == [usd("0", listed=False)]
    [own] = (await door.price("m"))["own"]
    assert (own["since"], own["price"]) == (None, rates("0"))

    revision = (await door.price("m"))["revision"]
    assert (await door.ask("m", revision=revision))["outcome"] == "complete"
    assert await door.costs() == before
    item = await door.price("m")
    assert (item["own"], item["list_price"]) == ([], True)
    again = await door.ask("m", revision=item["revision"])
    assert (again["outcome"], again["payload"]["reason"]) == ("rejected", "no_such_price")


async def test_a_price_set_for_later_is_shown_and_gives_way_to_one_from_now_on(door):
    await door.record.add_calls([row(model="m")])
    later = datetime.now(UTC) + timedelta(days=9)
    for since, amount in ((CALL.at - timedelta(days=1), 1), (later, 5)):
        await SqlPrices(door.engine).change_price(
            "m", costing("m", amount), since=since, operation_id=f"generated:{amount}",
            actor=None)
    item = await door.price("m")
    assert item["price"]["input"] == "1"
    assert [own["price"]["input"] for own in item["own"]] == ["5", "1"]
    await door.set("m", "2", "from_now")
    assert [own["price"]["input"] for own in (await door.price("m"))["own"]] == ["2", "1"]
    async with door.engine.connect() as conn:  # and the record keeps what went with it
        [gone] = (await conn.execute(sa.select(MANAGED_OPERATION.c.snapshot).where(
            MANAGED_OPERATION.c.actor == "unitadmin"))).scalars().one()["changes"]["m"]["later"]
    assert (gone["input"], gone["since"]) == ("5", later.isoformat())


async def test_one_model_that_answered_by_two_names_has_one_price(door):
    await door.record.add_calls([row(model="m-2026-01-01"), row(model="m"), row(model="maker/m")])
    await door.set("m-2026-01-01", "1")
    # Under a name of its own it would take the first one's price away from that one's past.
    await door.set("m", "2", "from_now")
    items = await door.items()
    assert [(item["id"], item["set_as"], item["price"]["input"], len(item["own"]))
            for item in items] == [
        (name, "m-2026-01-01", "2", 2) for name in ("m", "m-2026-01-01", "maker/m")]
    assert await door.costs() == [usd("1.01", listed=False)] * 3
    await door.ask("maker/m", revision=items[2]["revision"])
    assert not any(item["own"] for item in await door.items())


async def test_a_change_made_meanwhile_is_told_to_who_did_not_see_it(door):
    await door.record.add_calls([row(model="m")])
    seen = (await door.price("m"))["revision"]
    await door.set("m", "1", person="wsadmin")
    before = [one for one in await door.held() if one[0] == "m"]
    for of in ({"price": rates("2"), "applies": "from_now"}, {}):
        id_ = str(uuid.uuid4())
        said = await door.ask("m", id=id_, revision=seen, **of)
        assert (said["status"], said["outcome"], said["payload"]["reason"]) == (
            200, "rejected", "stale_revision")
        assert said["payload"]["revision"] == (await door.price("m"))["revision"] != seen
        assert [one for one in await door.held() if one[0] == "m"] == before
        # It stays refused, also once what the asker saw is there again.
        await door.ask("m", "wsadmin", revision=(await door.price("m"))["revision"])
        assert (await door.price("m"))["revision"] == seen
        again = await door.ask("m", id=id_, revision=seen, **of)
        assert (again["outcome"], again["payload"]["reason"], again["payload"]["revision"]) == (
            "rejected", "stale_revision", (await door.price("m"))["revision"])
        read = await door.get(f"{OPERATIONS}/{id_}")
        assert (read["payload"]["outcome"], read["payload"]["reason"]) == (
            "rejected", "stale_revision")
        await door.set("m", "1", person="wsadmin")
        before = [one for one in await door.held() if one[0] == "m"]


async def test_of_two_changes_at_once_the_second_did_not_see_the_first(door):
    await door.record.add_calls([row(model="m")])
    seen = (await door.price("m"))["revision"]
    said = await asyncio.gather(*(
        door.ask("m", person, price=rates(amount), applies="from_now", revision=seen)
        for person, amount in (("unitadmin", "1"), ("wsadmin", "2"))))
    assert sorted(one["outcome"] for one in said) == ["complete", "rejected"]
    assert len((await door.price("m"))["own"]) == 1


async def test_the_same_operation_is_one_and_its_id_is_the_askers_own(door):
    await door.record.add_calls([row(model="m")])
    of = {"id": str(uuid.uuid4()), "price": rates("1"), "applies": "from_now",
          "revision": (await door.price("m"))["revision"]}
    first = await door.ask("m", **of)
    held = await door.held()
    assert (await door.ask("m", **of))["payload"] == first["payload"]
    assert await door.held() == held
    for changed in ({"price": rates("2")}, {"applies": "every_call"}, {"subject": "other"}):
        other = await door.ask("m", **{**of, **changed})
        assert (other["outcome"], other["payload"]["reason"]) == (
            "rejected", "operation_conflict"), changed
    assert await door.held() == held
    assert (await door.get(f"{OPERATIONS}/{of['id']}"))["payload"] == first["payload"]
    assert (await door.get(f"{OPERATIONS}/{of['id']}", "wsadmin"))["outcome"] == "nothing_found"
    # Somebody else's own operation by the same id is another one.
    theirs = await door.ask("m", "wsadmin", **{
        **of, "revision": (await door.price("m"))["revision"]})
    assert theirs["outcome"] == "complete"


async def test_without_the_action_there_is_nothing_to_read_and_nothing_to_change(door):
    await door.record.add_calls([row(model="m")])
    revision = (await door.price("m"))["revision"]
    held = await door.held()
    for person in ({*ADMINS} - {"unitadmin", "wsadmin"}) | {"viewer", "members"}:
        told = await door.get(PRICES, person)
        assert (told["outcome"], told["payload"]) == ("nothing_found", None), person
        for of in ({"price": rates("1"), "applies": "every_call"}, {}):
            said = await door.ask("m", person, revision=revision, **of)
            assert (said["outcome"], said["payload"]) == ("denied", None), person
    door.may["fresh"] = False
    for of in ({"price": rates("1"), "applies": "every_call"}, {}):
        assert (await door.ask("m", revision=revision, **of))["status"] == 403
    assert await door.held() == held


async def test_who_loses_the_action_while_their_proof_is_checked_changes_nothing(door):
    held = await door.held()
    door.may["taken_meanwhile"] = True
    said = await door.ask("m", price=rates("1"), applies="every_call", revision="x")
    assert (said["outcome"], said["payload"]) == ("denied", None)
    assert await door.held() == held


@pytest.mark.parametrize("wrong", [
    {"price": {**rates("1"), "input": "-1"}}, {"price": {**rates("1"), "input": "1e3"}},
    {"price": {**rates("1"), "input": "NaN"}}, {"price": {**rates("1"), "input": 1}},
    {"price": {**rates("1"), "input": "\u0661"}}, {"price": {**rates("1"), "output": "1\n"}},
    {"price": {**rates("1"), "currency": "usd"}},
    {"price": {"currency": "USD", "input": "1", "output": "1"}}, {"applies": "2026-01-01"},
    {"subject": ""}, {"subject": "a\0b"}, {"subject": "m "}, {"subject": "n" * 129}])
async def test_what_is_no_price_is_refused_before_anything_is_recorded(door, wrong):
    said = await door.ask("m", **{
        "price": rates("1"), "applies": "from_now", "revision": "x", **wrong})
    assert said["status"] == 400
    assert await door.held() == []


async def test_who_changed_a_price_from_what_to_what_is_among_the_changes(door):
    await door.record.add_calls([row(model="m")])
    await door.set("m", "1")
    await door.set("m", "2", "from_now", person="wsadmin")
    refused = await door.ask("m", price=rates("3"), applies="every_call", revision="x")
    assert refused["outcome"] == "rejected"  # it changed nothing, so it is not among them
    await door.ask("m", revision=(await door.price("m"))["revision"])
    taken, second, first = await door.items(CHANGES)
    assert {(one["change"], one["subject"]) for one in (taken, second, first)} == {("price", "m")}
    assert (first["before"], first["after"], first["by"]["id"]) == (
        None, {**rates("1"), "since": None}, "unitadmin")
    assert (second["before"], second["by"]["id"]) == (first["after"], "wsadmin")
    assert second["after"].items() > rates("2").items() and second["after"]["since"]
    assert (taken["before"], taken["after"]) == (second["after"], None)
    assert "unitadmin" not in json.dumps([one["id"] for one in (taken, second, first)])


async def test_the_command_goes_the_same_way_and_names_nobody(door, capsys):
    store = SqlPrices(door.engine)
    await door.record.add_calls([row(model="m")])
    seen = (await door.price("m"))["revision"]
    asked = argparse.Namespace(
        model="m", currency="USD", input=Decimal(1), output=Decimal(5), cached=None,
        valid_from=CALL.at, text="")
    assert await price_cli._set(store, asked) == 0
    item = await door.price("m")
    [own] = item["own"]
    assert (own["price"]["cached"], own["set_by"], bool(own["set_at"])) == ("1", None, True)
    assert datetime.fromisoformat(own["since"]) == CALL.at
    said = await door.ask("m", revision=seen)
    assert said["payload"]["reason"] == "stale_revision"
    [change] = await door.items(CHANGES)
    assert (change["change"], change["by"]) == ("price", None)
    assert [await price_cli._unset(store, asked) for _ in range(2)] == [0, 1]
    assert await price_cli._list(store, asked) == 0
    assert (await door.price("m"))["own"] == []
    capsys.readouterr()


@pytest.mark.parametrize("web", ["m", "m-20250101"])
async def test_the_command_leaves_calls_of_before_their_price_whatever_name_it_is_given(
    door, capsys, web,
):
    await door.record.add_listed([costing("m", 10)])
    await door.record.add_calls([row(model="m-20250101"), row(model="m")])
    await door.set(web, "0")
    before = await door.costs()
    assert before == [usd("0", listed=False)] * 2
    later = datetime.now(UTC) + timedelta(days=30)
    for name in ("m-20250101", "m"):
        assert await price_cli._set(SqlPrices(door.engine), argparse.Namespace(
            model=name, currency="USD", input=Decimal(1), output=Decimal(5), cached=None,
            valid_from=later)) == 0
        assert capsys.readouterr().out.startswith(f"{web}: set, USD 1 in")
        assert await door.costs() == before
    assert {(item["set_as"], len(item["own"])) for item in await door.items()} == {(web, 2)}


async def test_prices_that_cannot_be_read_are_unavailable(door):
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE model_price RENAME TO model_price_away"))
    try:
        assert (await door.get(PRICES))["outcome"] == "unavailable"
        said = await door.ask("m", revision="x")
        assert (said["status"], said["outcome"]) == (503, "unavailable")
    finally:
        async with door.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE model_price_away RENAME TO model_price"))
