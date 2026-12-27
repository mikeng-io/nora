"""A line that is held open: who may open one, what a browser must prove for it, and that it ends
with the session or the leave that opened it. Generated placeholders."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from pydantic import TypeAdapter

from nora.app.api import build_public_door, public_routes
from nora.domain.api import (
    SESSION_COOKIE_NAME,
    Caller,
    CallerKind,
    ContractName,
    ServiceRegistration,
)
from nora.web.v1 import LineRoute
from nora.web.v1.part import build_service_door
from nora.web.v1.services import Services, issue_service_credential
from tests.web.test_live_changes_api import HEADERS, PERSON, SESSION, TOKEN, _world

PORTAL = "https://portal.example"
PATH = "/v1/voice/lines"
COOKIE = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN}"}


@dataclass
class Lines:
    may: bool | Exception | None = True
    carried: list[Caller] = field(default_factory=list)

    def route(self, *kinds: CallerKind) -> LineRoute:
        async def may_open(_caller: Caller) -> bool | None:
            if isinstance(self.may, Exception):
                raise self.may
            return self.may

        async def carry(caller: Caller, line: web.WebSocketResponse) -> None:
            self.carried.append(caller)
            async for message in line:
                await line.send_str(message.data)

        words: tuple[str, TypeAdapter[Any]] = ("words", TypeAdapter(str))
        return LineRoute(
            stable_name="lines", path=PATH, callers=frozenset(kinds), may_open=may_open,
            carry=carry, incoming=words, outgoing=words, max_message_bytes=100, summary="A line.",
            description="A line.", not_offered="None.", check_seconds=0.02, check_timeout=1.0)


@pytest.fixture
async def public(aiohttp_client: Any) -> AsyncIterator[tuple[Any, Lines, Any]]:
    world, lines = await _world(), Lines()
    app = build_public_door(
        routes=public_routes(bindings=world["bindings"], sessions=world["sessions"]),
        metrics=world["metrics"], bindings=world["bindings"], sessions=world["sessions"],
        portal_origin=PORTAL, line=lines.route(CallerKind.PERSON))
    yield await aiohttp_client(app), lines, world["sessions"]


async def _refused(client: Any, **headers: str) -> int:
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await client.ws_connect(PATH, headers=headers)
    return refused.value.status


async def _ended(line: Any) -> bool:
    message = await line.receive(timeout=5)
    return message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.CLOSING)


@pytest.mark.parametrize("headers", [HEADERS, {**COOKIE, "Origin": PORTAL}],
                         ids=["a token", "the portal's own page"])
async def test_a_person_holds_a_line_open(public, headers) -> None:
    client, lines, _ = public
    line = await client.ws_connect(PATH, headers=headers)
    await asyncio.sleep(0.1)  # several checks go by
    await line.send_str("still here")
    assert await line.receive_str(timeout=5) == "still here"
    assert [caller.person_id for caller in lines.carried] == [PERSON]
    await line.close()


@pytest.mark.parametrize(("headers", "status"), [
    ({}, 401), ({"Authorization": "Bearer unknown"}, 401), (COOKIE, 403),
    ({**COOKIE, "Origin": "https://attacker.example"}, 403), ({**COOKIE, "Origin": "null"}, 403),
], ids=["nobody", "an unknown token", "a cookie alone", "another site", "a null origin"])
async def test_a_line_is_not_opened_for(public, headers, status) -> None:
    client, lines, _ = public
    assert await _refused(client, **headers) == status
    assert lines.carried == []


@pytest.mark.parametrize(("may", "status"), [
    (False, 404), (None, 503), (RuntimeError("planted"), 503)],
    ids=["not offered", "cannot be told", "the check failed"])
async def test_a_line_needs_a_clear_yes(public, may, status) -> None:
    client, lines, _ = public
    lines.may = may
    assert await _refused(client, **HEADERS) == status
    assert lines.carried == []


async def test_a_request_that_is_no_websocket_or_has_parameters_opens_nothing(public) -> None:
    client, lines, _ = public
    assert (await client.get(PATH, headers=HEADERS)).status == 400
    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        await client.ws_connect(PATH + "?person=other", headers=HEADERS)
    assert refused.value.status == 400
    assert lines.carried == []


async def test_a_line_ends_with_the_session_that_opened_it(public) -> None:
    client, _, sessions = public
    line = await client.ws_connect(PATH, headers=HEADERS)
    sessions.end(SESSION)
    assert await _ended(line)


async def test_a_line_ends_once_the_leave_is_taken_back(public) -> None:
    client, lines, _ = public
    line = await client.ws_connect(PATH, headers=HEADERS)
    lines.may = False
    assert await _ended(line)


async def test_a_line_outlives_one_check_that_failed_but_not_two(public) -> None:
    client, lines, _ = public
    line = await client.ws_connect(PATH, headers=HEADERS)
    lines.may = None
    assert await _ended(line)


@pytest.mark.parametrize(("contract", "collections", "status"), [
    (ContractName.VOICE, {"voice.lines"}, 101), (ContractName.GRAPH, None, 404)],
    ids=["its own line", "nothing of this contract"])
async def test_a_service_opens_only_the_line_it_is_registered_for(
    aiohttp_client, contract, collections, status,
) -> None:
    lines = Lines()
    credential, recogniser = issue_service_credential()
    client = await aiohttp_client(build_service_door(
        services=Services([(ServiceRegistration(
            name="lines-host", contracts=frozenset({contract}),
            collections=None if collections is None else frozenset(collections)), recogniser)]),
        routes=(), record=lambda *_: None, trace_id=lambda: None,
        line=lines.route(CallerKind.SERVICE)))
    assert await _refused(client, Authorization="Bearer other") == 401
    headers = {"Authorization": f"Bearer {credential}"}
    if status != 101:
        assert await _refused(client, **headers) == status
        assert lines.carried == []
        return
    line = await client.ws_connect(PATH, headers=headers)
    await line.send_str("here")
    assert await line.receive_str(timeout=5) == "here"
