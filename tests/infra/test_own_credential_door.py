"""A bridge without a token of its own over the real private door: it waits, takes what was given
to Nora, goes on while she is away, follows each change without a start, and nobody else is
handed anything."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.app.api import build_private_door
from nora.app.connecting import SetAside, kept_at_host, up_unless_set_aside
from nora.app.connection_trials import Tried, _telegram
from nora.app.own_credential_api import OwnCredentials, own_credentials_route
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.connections import KnownService
from nora.domain.credentials import SecretValue
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.obs.metrics import Metrics
from nora.platform.bridge.own_credential import (
    CREDENTIAL_ENV,
    URL_ENV,
    NoraAwayError,
    PrivateDoor,
    say_at_host,
    serve_with_own,
)
from nora.testing.telegram_bot_api import FakeBotApi
from nora.web.v1.services import Services, issue_service_credential
from tests.infra.test_connection_operations_door import (
    HERS,
    OTHER,
    VALUE,
    Nora,
    Platforms,
    logins,  # noqa: F401 — the fixture
    nora,  # noqa: F401 — the fixture
)

TOKEN = "7001:made-up-token"  # noqa: S105 — nobody's
PATH, OPERATOR = "/v1/system/own-credentials", "operator-token-of-this-test"
BRIDGE = ServiceRegistration("telegram-bridge", frozenset({ContractName.SYSTEM}),
                             connection="telegram")
#: Registered for the same contract without a list, which is all of its collections.
COLLECTOR = ServiceRegistration("collector", frozenset({ContractName.SYSTEM}))


@dataclass
class Private:
    """Nora's private door, and a bridge that runs what it is told to."""

    server: TestServer
    own: OwnCredentials
    credentials: dict[str, str]
    #: What the bridge does, in its order: `waits`, or the token it runs with.
    did: list[str] = field(default_factory=list)
    asked: asyncio.Condition = field(default_factory=asyncio.Condition)

    def door(self, name: str = "telegram-bridge") -> PrivateDoor:
        found = PrivateDoor.from_env({
            URL_ENV: str(self.server.make_url("")), CREDENTIAL_ENV: self.credentials[name]})
        assert found is not None
        return found

    async def _until_stopped(self, what: str) -> None:
        self.did.append(what)
        try:
            await asyncio.Event().wait()
        finally:
            self.did.append("stopped")

    async def _next(self, _seconds: float) -> None:
        async with self.asked:
            self.asked.notify_all()
            await self.asked.wait()

    async def turn(self) -> None:
        """Let the bridge ask once more and carry out what it was told."""
        async with self.asked:
            self.asked.notify_all()
            await asyncio.wait_for(self.asked.wait(), 10)
        await asyncio.sleep(0)

    def bridge(self) -> asyncio.Task[None]:
        return asyncio.create_task(serve_with_own(
            self.door(), waiting=lambda: self._until_stopped("waits"),
            running=self._until_stopped, sleep=self._next))


@pytest.fixture
async def private(nora: Nora) -> AsyncIterator[Private]:  # noqa: F811 — the fixture above
    assert nora.main._custody is not None
    own = OwnCredentials(nora.main._custody, nora.main._desk)
    issued = {who.name: (who, *issue_service_credential()) for who in (BRIDGE, COLLECTOR)}
    server = TestServer(build_private_door(
        routes=(own_credentials_route(own),), metrics=Metrics(), token=OPERATOR,
        services=Services([(who, recogniser) for who, _, recogniser in issued.values()])))
    await server.start_server()
    try:
        yield Private(server, own, {name: made[1] for name, made in issued.items()})
    finally:
        await server.close()


async def test_a_bridge_waits_and_follows_every_change_without_a_start(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    bridge = private.bridge()
    async with private.asked:
        await asyncio.wait_for(private.asked.wait(), 10)
    assert private.did == ["waits"]

    await nora.connect_telegram()
    await private.turn()
    assert private.did == ["waits", "stopped", VALUE]
    await private.turn()
    assert private.did[-1] == VALUE  # told again that it holds the right one
    handed = await nora.sql("SELECT count(*) FROM credential_event WHERE process = :who "
                            "AND act = 'open'", who="telegram-bridge")
    assert handed[0][0] == 1

    nora.answers[OTHER] = Tried("works", HERS)
    await nora.done(await nora.give("telegram", OTHER))
    await private.turn()
    assert private.did[-2:] == ["stopped", OTHER]

    await nora.done(await nora.ask("pause_connection", "telegram"))
    await private.turn()
    assert private.did[-2:] == ["stopped", "waits"]
    await nora.done(await nora.ask("resume_connection", "telegram"))
    await private.turn()
    assert private.did[-2:] == ["stopped", OTHER]

    await nora.done(await nora.ask("disconnect", "telegram"))
    await private.turn()
    assert private.did[-2:] == ["stopped", "waits"]
    bridge.cancel()
    await asyncio.wait({bridge})
    assert private.did[-1] == "stopped"


async def test_a_bridge_goes_on_with_what_it_has_while_nora_is_away(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    await nora.connect_telegram()
    bridge = private.bridge()
    async with private.asked:
        await asyncio.wait_for(private.asked.wait(), 10)
    assert private.did[-1] == VALUE
    await private.server.close()
    await private.turn()
    await private.turn()
    assert private.did[-1] == VALUE and not bridge.done()
    bridge.cancel()
    await asyncio.wait({bridge})


async def test_a_bridge_whose_work_ends_ends_too(private: Private) -> None:
    async def broken() -> None:
        raise RuntimeError("no journal")

    with pytest.raises(RuntimeError, match="no journal"):
        await asyncio.wait_for(serve_with_own(
            private.door(), waiting=broken, running=private._until_stopped,
            sleep=private._next), 10)


async def test_only_the_service_of_that_connection_is_handed_it(
    nora: Nora, private: Private, aiohttp_client: Callable[..., Any],  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    await nora.connect_telegram()
    client = await aiohttp_client(private.server)
    with caplog.at_level(logging.DEBUG):
        for bearer, status in ((private.credentials["collector"], 200), (OPERATOR, 404),
                               ("nora_service_nobody", 401)):
            response = await client.get(PATH, headers={"Authorization": f"Bearer {bearer}"})
            text = await response.text()
            assert (response.status, VALUE in text) == (status, False), text
            if status == 200:
                assert json.loads(text)["outcome"] == "nothing_found"
        told = await private.door().ask(None)
    assert (told.state, told.value) == ("given", VALUE)
    assert VALUE not in repr(told) and VALUE not in caplog.text


async def test_where_no_credential_is_taken_the_bridge_that_is_registered_finds_nothing(
    aiohttp_client: Callable[..., Any],
) -> None:
    """And its registration does not keep the door, and so Nora, from starting."""
    listed = replace(BRIDGE, collections=frozenset({"system.own-credentials"}))
    credential, recogniser = issue_service_credential()
    client = await aiohttp_client(build_private_door(
        routes=(own_credentials_route(None),), metrics=Metrics(), token=OPERATOR,
        services=Services([(listed, recogniser)])))
    response = await client.get(PATH, headers={"Authorization": f"Bearer {credential}"})
    assert (response.status, (await response.json())["outcome"]) == (200, "nothing_found")


async def test_a_bridge_with_the_hosts_token_says_so_and_nothing_is_given_beside_it(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    [telegram] = [s for s in nora.connections.services(None) if s.id == "telegram"]
    services = [replace(telegram, enabled=True)]
    registry = type("R", (), {"states": {"telegram": "live"}, "identities": {}})()
    nora.main._at_host = lambda used: kept_at_host(
        services, {}, registry, private.own.at_host, used)
    turns: list[float] = []

    async def once(seconds: float) -> None:
        turns.append(seconds)
        raise asyncio.CancelledError

    # Until a bridge said how it is, one that nothing was given to is taken to have the host's.
    await nora.main.once()
    assert (await nora.shown("telegram"))["at_host"] is True
    await private.door().ask(None)
    await nora.main.once()
    assert (await nora.shown("telegram"))["at_host"] is False

    given = await nora.give("telegram", VALUE)
    with pytest.raises(asyncio.CancelledError):
        await say_at_host(private.door(), sleep=once)
    assert await nora.done(given) == ("rejected", "at_host")
    shown = await nora.shown("telegram")
    assert (shown["at_host"], shown["offers"], shown["bound"], len(turns)) == (True, [], True, 1)


@pytest.mark.parametrize(("state", "used", "said", "kept"), [
    ("live", False, None, True), ("degraded", False, None, False), ("degraded", False, True, True),
    ("live", False, False, False), ("not_set_up", False, None, False),
    ("live", True, True, False), ("live", True, None, False)])
def test_where_one_could_be_given_here_it_is_the_hosts_by_word_or_while_it_is_live(
    state: str, used: bool, said: bool | None, kept: bool,
) -> None:
    service = KnownService("telegram", "chat", "Telegram", "paste", ("token",), enabled=True,
                           connects=True)
    registry = SimpleNamespace(states={"telegram": state}, identities={})
    found = kept_at_host([service], {}, registry, {} if said is None else {"telegram": said},
                         ["telegram"] if used else [])
    assert ("telegram" in found) is kept


def _with_its_platform(nora: Nora, private: Private) -> Platforms:  # noqa: F811
    """The main process as it is put together, over a platform whose bridge answers."""
    [telegram] = [s for s in nora.connections.services(None) if s.id == "telegram"]
    platforms = Platforms()
    platforms.answers.set()
    nora.main._bridges, nora.main._platforms = private.own.at_host, SetAside(platforms)
    nora.main._at_host = lambda used: kept_at_host(
        [replace(telegram, enabled=True)], {}, platforms, private.own.at_host, used)
    return platforms


async def _a_turn(nora: Nora) -> None:  # noqa: F811
    await nora.main.once()
    for _ in range(3):
        await asyncio.sleep(0)


async def test_with_the_hosts_token_back_a_disconnect_leaves_the_platform_open(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    await nora.connect_telegram()
    platforms = _with_its_platform(nora, private)
    await private.door().ask("host")
    given = await nora.give("telegram", OTHER)
    assert await nora.done(given) == ("rejected", "at_host")
    assert OTHER not in nora.tried
    assert await nora.done(await nora.ask("disconnect", "telegram")) == ("complete", None)
    await _a_turn(nora)
    shown = await nora.shown("telegram")
    assert (platforms.live, shown["at_host"], shown["offers"]) == (True, True, [])


async def test_a_bridge_that_says_later_that_it_has_the_hosts_is_open_again(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    await nora.connect_telegram()
    platforms = _with_its_platform(nora, private)
    # It has said nothing yet: then what it had was given here, and is gone.
    assert await nora.done(await nora.ask("disconnect", "telegram")) == ("complete", None)
    await _a_turn(nora)
    assert (platforms.live, (await nora.shown("telegram"))["state"]) == (False, "not_set_up")
    await private.door().ask("host")
    await _a_turn(nora)
    assert (platforms.live, (await nora.shown("telegram"))["at_host"]) == (True, True)


async def test_a_pause_holds_also_where_the_bridge_has_the_hosts_and_after_a_start(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    await nora.connect_telegram()
    _with_its_platform(nora, private)
    await private.door().ask("host")
    assert await nora.done(await nora.ask("pause_connection", "telegram")) == ("complete", None)
    platforms = _with_its_platform(nora, private)  # a start finds the bridge live
    await _a_turn(nora)
    assert (platforms.live, (await nora.shown("telegram"))["state"]) == (False, "paused")
    assert await nora.done(await nora.ask("resume_connection", "telegram")) == ("complete", None)
    await _a_turn(nora)
    assert platforms.live is True


async def test_a_bridge_cannot_take_the_one_in_use_out_of_reach(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    await nora.connect_telegram()
    platforms = _with_its_platform(nora, private)
    assert (await private.door().ask("host")).value is None
    await nora.main.once()
    shown = await nora.shown("telegram")
    assert (shown["at_host"], shown["offers"]) == (False, ["replace", "pause", "disconnect"])
    assert await nora.done(await nora.ask("pause_connection", "telegram")) == ("complete", None)
    assert platforms.live is False
    assert await nora.done(await nora.ask("disconnect", "telegram")) == ("complete", None)
    assert not await nora.sql("SELECT 1 FROM credential")


async def test_a_token_that_does_not_open_is_tried_once_however_often_its_bridge_asks(
    nora: Nora, private: Private,  # noqa: F811
) -> None:
    await nora.connect_telegram()
    await nora.sql("UPDATE credential SET sealed_data_key = sealed_data_key || '\\x00'::bytea")
    for _ in range(3):
        with pytest.raises(NoraAwayError):
            await private.door().ask(None)
    assert len(await nora.sql("SELECT 1 FROM credential_event WHERE act = 'open' "
                              "AND failure IS NOT NULL")) == 1


async def test_a_token_goes_to_no_other_address_than_telegrams(
    aiohttp_server: Callable[..., Any],
) -> None:
    asked: list[str] = []

    async def answer(request: web.Request) -> web.Response:
        asked.append(request.path)
        return web.Response(status=307, headers={"Location": "/elsewhere"})

    app = web.Application()
    app.router.add_route("*", "/{rest:.*}", answer)
    server = await aiohttp_server(app)
    tried = await _telegram(SecretValue(TOKEN),
                            base_url=str(server.make_url("")).rstrip("/"))
    assert (tried.account, asked) == (None, [f"/bot{TOKEN}/getMe"])


async def test_after_a_start_a_paused_platform_is_no_lost_account(
    nora: Nora,  # noqa: F811
) -> None:
    was_up = up_unless_set_aside(nora.owner)
    async with nora.owner.begin() as conn:
        await conn.execute(sa.insert(SOURCE_HEALTH).values(
            source="telegram", scope="", event="poll", outcome="up", detail="",
            at_ms=1_700_000_000_000))
    assert await was_up("telegram") is True  # with the host's token, whatever happens to it
    await nora.connect_telegram()
    assert await was_up("telegram") is True
    await nora.done(await nora.ask("pause_connection", "telegram"))
    assert await was_up("telegram") is False
    await nora.done(await nora.ask("resume_connection", "telegram"))
    assert await was_up("telegram") is True
    await nora.done(await nora.ask("disconnect", "telegram"))
    assert await was_up("telegram") is False


async def test_a_token_is_tried_at_telegram_and_whose_bot_it_is_is_asked(
    nora: Nora, aiohttp_server: Any, caplog: pytest.LogCaptureFixture,  # noqa: F811
) -> None:
    token = "7001:planted-token-of-a-stand-in"  # noqa: S105 — made up
    there = FakeBotApi(token=token, bot_id=7001, username="her_bot")
    app, paths = there.app(), []

    @web.middleware
    async def keep(request: web.Request, handler: Any) -> Any:
        paths.append(request.path)
        return await handler(request)

    app.middlewares.append(keep)
    server = await aiohttp_server(app)
    trial = functools.partial(_telegram, base_url=str(server.make_url("")).rstrip("/"))
    with caplog.at_level(logging.DEBUG):
        assert await trial(SecretValue(token)) == Tried("works", HERS)
        assert (await trial(SecretValue("7001:another-token"))).end == "turned_away"
        for no_token in ("7001", "../7001:x", "7001:a/../getMe", "7001:a?b"):
            assert (await trial(SecretValue(no_token))).end == "turned_away"
        # Two were asked about; the rest would have been a part of the address.
        assert paths == [f"/bot{token}/getMe", "/bot7001:another-token/getMe"]
        await server.close()
        assert (await trial(SecretValue(token))).end == "no_answer"
    assert not [r for r in caplog.records
                if r.name != "aiohttp.access" and "planted-token" in repr(vars(r))]
