"""Signing in at Telegram's own page through `nora public-door`, over real Postgres and the pinned
Ory stack. Telegram is a stand-in that signs real tokens. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import logging
import tomllib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
import tomli_w

import nora.people.app.account_sign_in as account_sign_in
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.infra.ory import KratosClient
from nora.infra.telegram_sign_in import TelegramSignIn
from nora.people.adapters.kratos_sessions import KratosSessionOpener
from tests.integration.door_beside_nora_world import (
    PORTAL_ORIGIN,
    Beside,
    Door,
    Signal,
    set_secrets,
    write_config,
)
from tests.integration.public_door_world import ory
from tests.integration.telegram_oidc import CLIENT_ID, CLIENT_SECRET, TelegramOidc

pytestmark = pytest.mark.integration

__all__ = ["ory"]

ASH, STRANGER = 5000000101, 5000000303
REFUSED = (401, {"error": "unauthorized"}, "")
UNAVAILABLE = (503, {"error": "unavailable"}, "")


@pytest.fixture
async def telegram(aiohttp_server: Any, monkeypatch: pytest.MonkeyPatch) -> TelegramOidc:
    stand_in = TelegramOidc()
    server = await aiohttp_server(stand_in.app())
    monkeypatch.setattr(TelegramSignIn, "address", str(server.make_url("")).rstrip("/"))
    return stand_in


@pytest.fixture
def world(
    example_config_path: Path, tmp_path: Path, ory: Any, monkeypatch: pytest.MonkeyPatch,
    clean_pg_url: str,
) -> Beside:
    set_secrets(monkeypatch)
    monkeypatch.setenv("AUTH_TELEGRAM_ID", CLIENT_ID)
    monkeypatch.setenv("AUTH_TELEGRAM_SECRET", CLIENT_SECRET)
    path = write_config(example_config_path, tmp_path, ory, "http://127.0.0.1:9")
    cfg = tomllib.loads(path.read_text())
    cfg["identity"]["managed"]["sign_in_providers"] = ["telegram"]
    path.write_text(tomli_w.dumps(cfg))
    return Beside(path, Signal(), clean_pg_url)


@pytest.fixture
async def door(world: Beside, telegram: TelegramOidc) -> AsyncIterator[Door]:
    async with world.door() as opened:
        yield opened


async def _admit(door: Door, ory: Any, user_id: int) -> str:
    """Somebody whom Nora knows on Telegram alone."""
    person = f"telegram-{uuid.uuid4().hex[:8]}"
    async with aiohttp.ClientSession() as http:
        _, identity = await KratosClient(http, ory.kratos_admin).create_identity(
            external_id=person, traits={"display_name": "Telegram Person"})
    assert identity is not None
    managed: Any = door.process.parts.shared.managed
    registered = await managed.bindings.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name="Telegram Person",
                             kratos_identity_id=identity.kratos_identity_id),
        account=ManagedAccount(
            str(uuid.uuid4()), person, "telegram",
            frozenset({Identifier("telegram", "user_id", str(user_id))}), AccountState.BOUND))
    assert registered.status.value == "complete", registered
    return person


async def _begin(door: Door) -> tuple[str, str]:
    status, begun, _ = await door.call(
        "POST", "/v1/sign-in/provider", json={"provider": "telegram"})
    assert status == 200, begun
    return begun["ceremony"], begun["url"]


async def _finish(door: Door, ceremony: str, answer: dict[str, str]) -> tuple[int, Any, str]:
    """The status, the answer and the session's token, empty when none was opened."""
    status, body, resp = await door.call("POST", "/v1/sign-in/provider-session", json={
        "provider": "telegram", "ceremony": ceremony, **answer})
    cookie = resp.cookies.get(SESSION_COOKIE_NAME)
    return status, body, "" if cookie is None else cookie.value


async def _sign_in(door: Door, telegram: TelegramOidc, account: int) -> tuple[int, Any, str]:
    """One browser: to Telegram, accepted there, and back."""
    ceremony, url = await _begin(door)
    return await _finish(door, ceremony, telegram.approve(url, account))


async def _sessions(door: Door, person: str) -> int:
    _, held = await door.process.parts.sessions.list_sessions(external_id=person)
    assert held is not None
    return len(held)


async def test_somebody_known_on_telegram_alone_signs_in_and_the_session_proves_that_account(
    world: Beside, door: Door, telegram: TelegramOidc, ory: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    await _admit(door, ory, ASH)
    _, ways, _ = await door.call("POST", "/v1/sign-in/ways", json={})
    assert ways["providers"] == ["telegram"]

    ceremony, url = await _begin(door)
    asked = parse_qs(urlsplit(url).query)
    assert asked["scope"] == ["openid profile"]
    assert asked["redirect_uri"] == [f"{PORTAL_ORIGIN}/self-service/methods/oidc/callback"]
    answer = telegram.approve(url, ASH)
    status, body, token = await _finish(door, ceremony, answer)
    assert (status, set(body)) == (200, {"expires_at"}) and token

    _, accounts, _ = await door.call("GET", "/v1/management/accounts", token=token)
    account, = accounts["payload"]["items"]
    assert account["platform"] == "telegram" and account["reason"] != "account_not_proved"
    _, sessions, _ = await door.call("GET", "/v1/management/sessions", token=token)
    assert [item["method"] for item in sessions["payload"]["items"]] == ["other"], "not a code"
    rows = await world.every_row()
    assert any("telegram_oidc" in row and str(ASH) in row for row in rows)
    logged = " ".join(record.getMessage() for record in caplog.records)
    for secret in (answer["code"], answer["state"], asked["nonce"][0], ceremony, CLIENT_SECRET):
        assert secret not in logged and not any(secret in row for row in rows)
    assert str(ASH) not in logged


async def test_a_stranger_and_somebody_suspended_are_refused_in_the_same_words(
    door: Door, telegram: TelegramOidc, ory: Any,
) -> None:
    person = await _admit(door, ory, ASH)
    assert await _sign_in(door, telegram, STRANGER) == REFUSED
    bindings: Any = door.process.parts.shared.managed.bindings
    await bindings.set_lifecycle(person_id=person, lifecycle=PersonLifecycle.SUSPENDED)
    assert await _sign_in(door, telegram, ASH) == REFUSED
    assert await _sessions(door, person) == 0


async def test_an_account_that_moves_while_the_session_opens_signs_nobody_in(
    door: Door, telegram: TelegramOidc, ory: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    before, after = await _admit(door, ory, ASH), await _admit(door, ory, STRANGER)
    bindings: Any = door.process.parts.shared.managed.bindings
    opens = KratosSessionOpener.open_session

    async def opens_and_it_moves(self: Any, *, external_id: str) -> Any:
        opened = await opens(self, external_id=external_id)
        moved = await bindings.consolidate(survivor=after, former=before)
        assert external_id == before and moved.status.value == "complete", moved
        return opened

    monkeypatch.setattr(KratosSessionOpener, "open_session", opens_and_it_moves)
    assert await _sign_in(door, telegram, ASH) == REFUSED
    assert (await _sessions(door, before), await _sessions(door, after)) == (0, 0)


@pytest.mark.parametrize("wrong", [
    {"signs": "another key"}, {"signs": "none"}, {"signs": "HS256"},
    *({"changes": change} for change in (
        {"aud": "7000000002"}, {"aud": [CLIENT_ID, "7000000002"]}, {"aud": None},
        {"iss": "https://elsewhere.example"}, {"nonce": "of another request"}, {"nonce": None},
        {"exp": 1_700_000_000}, {"exp": None}, {"iat": 4_000_000_000}, {"iat": None},
        {"id": None}, {"id": f"0{ASH}"}, {"id": True}, {"id": -ASH}, {"id": float(ASH)})),
], ids=str)
async def test_a_token_that_does_not_fit_signs_nobody_in(
    door: Door, telegram: TelegramOidc, ory: Any, wrong: dict[str, Any],
) -> None:
    person = await _admit(door, ory, ASH)
    for name, value in wrong.items():
        setattr(telegram, name, value)
    assert await _sign_in(door, telegram, ASH) == REFUSED
    assert await _sessions(door, person) == 0


async def test_an_answer_counts_once_and_only_in_the_browser_that_asked(
    world: Beside, door: Door, telegram: TelegramOidc, ory: Any,
) -> None:
    person = await _admit(door, ory, ASH)
    telegram.used_codes_still_count = True  # so that only Nora can refuse it
    ceremony, url = await _begin(door)
    answer = telegram.approve(url, ASH)
    other, other_url = await _begin(door)
    theirs = {**answer, "state": parse_qs(urlsplit(other_url).query)["state"][0]}
    made_up = ("1" if ceremony[0] == "0" else "0") + ceremony[1:]
    for tab, brought in ((other, answer), (ceremony, theirs), (other, theirs), (made_up, answer)):
        assert await _finish(door, tab, brought) == REFUSED
    assert await _sessions(door, person) == 0

    # Another copy of the door, or this one after a restart, finishes what it began.
    async with world.door() as another:
        assert (await _finish(another, ceremony, answer))[0] == 200
    assert await _finish(door, ceremony, answer) == REFUSED
    assert await _sessions(door, person) == 1


async def test_an_answer_after_ten_minutes_is_refused(
    door: Door, telegram: TelegramOidc, ory: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _admit(door, ory, ASH)
    ceremony, url = await _begin(door)
    monkeypatch.setattr(account_sign_in, "_AWAY", account_sign_in._AWAY * -1)
    assert await _finish(door, ceremony, telegram.approve(url, ASH)) == REFUSED
    assert telegram.asked == []


@pytest.mark.parametrize("away", ["/token", "/.well-known/jwks.json", "silent"])
async def test_while_telegram_or_its_keys_are_away_it_is_unavailable(
    door: Door, telegram: TelegramOidc, ory: Any, away: str,
) -> None:
    person = await _admit(door, ory, ASH)
    telegram.away = away
    assert await _sign_in(door, telegram, ASH) == UNAVAILABLE
    assert await _sessions(door, person) == 0
    telegram.away = ""
    assert (await _sign_in(door, telegram, ASH))[0] == 200


async def test_a_silent_telegram_takes_no_connection_of_orys(
    world: Beside, telegram: TelegramOidc, ory: Any,
) -> None:
    # Nora waits for Telegram until the test ends its silence, however slow the machine is.
    cfg = tomllib.loads(world.config.read_text())
    cfg["identity"]["managed"]["timeout_seconds"] = 60.0
    world.config.write_text(tomli_w.dumps(cfg))
    async with world.door() as door:
        orys: Any = door.process.parts.shared.ory
        # So few that some that hang would take them all, and no idle one to use past the limit.
        orys.connector._limit, orys.connector._force_close = 2, True
        await _admit(door, ory, ASH)
        _, _, token = await _sign_in(door, telegram, ASH)
        telegram.away, telegram.asked = "silent", []
        waiting = [asyncio.create_task(_sign_in(door, telegram, ASH)) for _ in range(4)]
        async with asyncio.timeout(30):  # past it only if they do take one
            while len(telegram.asked) < 2:  # noqa: ASYNC110 — what reached the stand-in is polled
                await asyncio.sleep(0.01)
            _, session = await door.process.parts.sessions.whoami(token)
        assert session is not None and not any(task.done() for task in waiting)
        telegram.speaks.set()
        assert await asyncio.gather(*waiting) == [UNAVAILABLE] * 4


async def test_a_client_that_telegram_does_not_know_is_unavailable_and_said(
    world: Beside, telegram: TelegramOidc, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("AUTH_TELEGRAM_SECRET", "another")
    async with world.door() as door:
        assert await _sign_in(door, telegram, ASH) == UNAVAILABLE
    assert "refuses this client" in caplog.text


async def test_without_its_client_telegram_is_not_offered_and_the_start_says_so(
    world: Beside, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("AUTH_TELEGRAM_SECRET")
    async with world.door() as door:
        _, ways, _ = await door.call("POST", "/v1/sign-in/ways", json={})
        assert ways["providers"] == []
        for step, more in (("provider", {}), ("provider-session", {
                "ceremony": "a.1", "code": "c", "state": "s"})):
            status, _, _ = await door.call(
                "POST", f"/v1/sign-in/{step}", json={"provider": "telegram", **more})
            assert status == 503
    assert "AUTH_TELEGRAM_SECRET is unset" in caplog.text
