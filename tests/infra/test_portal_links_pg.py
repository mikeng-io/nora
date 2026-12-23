"""Links over real Postgres: what two processes at once may not both do, and what the stored
request answers, which the in-memory stores cannot prove."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.domain.identity import Identifier
from nora.domain.management import LinkSide
from nora.infra.sql.account_links import SqlLinkRequests
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.people.app.link_codes import LinkCodes
from nora.people.app.link_notices import LinkNotices
from tests.web.link_door_helpers import LINKS, LinkWorld

ADA = Identifier("discord", "user_id", "1001")
BEN = Identifier("signal", "uuid", "b0000001-0000-4000-8000-000000000001")


@pytest.fixture
async def processes(clean_pg_url: str) -> Any:
    """Two processes' stores on one database, each on an engine of its own."""
    engines = [create_sql_engine(clean_pg_url) for _ in range(2)]
    yield [(SqlBindingStore(e), SqlLinkRequests(e)) for e in engines]
    for engine in engines:
        await engine.dispose()


@pytest.fixture
async def world(processes: Any, aiohttp_client: Any) -> LinkWorld:
    w = await LinkWorld(*processes[0]).open(aiohttp_client)
    w.ada_account = await w.account("ada", ADA, label="Ada's Discord")
    w.ben_account = await w.account("ben", BEN)
    w.ada, w.ben = await w.sign_in("ada", ADA), await w.sign_in("ben", BEN)
    return w


async def test_two_processes_spend_one_code_once(processes, world):
    held = [LinkCodes(bindings, lifetime=timedelta(minutes=15),
                      clock=lambda: datetime.now(UTC)) for bindings, _ in processes]
    account = await world.bindings.record_for(account=BEN)
    code, _ = await held[0].issue(account)
    spent = await asyncio.gather(*(codes.spend(code) for codes in held * 3))
    assert sum(live is not None for live in spent) == 1
    assert await held[1].find(code) is None


async def test_the_whole_way_from_a_code_to_an_unlink_over_the_stored_request(world):
    opened = await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    link = await world.open_link(world.ada)
    assert link["id"] == opened["link"]
    assert link["effect"]["survivor"] == "brought"  # registered first, by the database's time
    sent = await world.links.challenge(link["id"], side=LinkSide.RECEIVING)
    for survivor in ("asked", "brought"):
        shown = await world.open_link(world.ben)
        await world.do(world.ben, "choose_survivor", shown["id"], revision=shown["revision"],
                       survivor=survivor)
    assert (await world.open_link(world.ada))["effect"]["survivor"] == "brought"
    assert await world.links.challenge(link["id"], side=LinkSide.RECEIVING) != sent

    assert (await world.approve(world.ada))["state"] == "waiting"
    assert (await world.approve(world.ben))["state"] == "linked"
    assert await world.holder_of(BEN) == "ada"
    assert (await world.read(world.ada, LINKS))["payload"]["items"] == []
    [done] = await world.links.that_brought(world.ben_account)
    assert (done.kept, done.brought) == (
        frozenset({world.ada_account}), frozenset({world.ben_account}))
    assert await world.links.that_brought(world.ada_account) == ()

    assert (await world.do(world.ada, "unlink", world.ben_account))["outcome"] == "complete"
    assert await world.holder_of(BEN) is None


async def test_a_lapsed_request_is_no_longer_open_and_an_old_one_is_not_looked_at(world):
    await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    [link] = await world.links.open_for("ada", now=world.now())
    assert await world.links.open_for("cat", now=world.now()) == ()
    assert await world.links.open_for("ada", now=link.expires_at) == ()
    assert await world.links.opened_since(link.created_at) == (link,)
    assert await world.links.opened_since(link.created_at + timedelta(seconds=1)) == ()


async def test_two_senders_send_each_notice_once(processes, world):
    class _Delivery:
        def __init__(self) -> None:
            self.sent: list[str] = []

        def holds(self, account: Any) -> bool:
            return True

        async def deliver(self, account: Any, text: str) -> bool:
            self.sent.append(account.account_id)
            return True

    await world.bring(world.ben, world.ben_account, world.ada, world.ada_account)
    delivery = _Delivery()
    senders = [LinkNotices(bindings, links, delivery) for bindings, links in processes]
    await asyncio.gather(*(sender.send_owed() for sender in senders * 2))
    assert sorted(delivery.sent) == sorted([world.ada_account, world.ben_account])
