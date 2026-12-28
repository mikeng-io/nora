"""`nora setup` before it touches the database: which address a passkey can be made at, and what it
says where nothing of hers answers."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web

from nora.app.cli import CliError
from nora.app.set_up_cli import address, answers, print_link
from nora.config_api import PublicDoorConfig
from tests.builders import override_config


def _reached_at(example_config: Any, origin: str, **changed: Any) -> Any:
    return override_config(example_config, {
        "api.public": PublicDoorConfig(enabled=True, portal_origin=origin),
        "identity.backend": "managed", **changed})


@pytest.mark.parametrize("origin", [
    "https://nora.example", "https://nora.example:8443", "http://localhost:4455",
    "http://127.0.0.1:9120"])
def test_a_passkey_can_be_made_over_https_and_on_the_machine_itself(
    example_config: Any, origin: str,
) -> None:
    assert address(_reached_at(example_config, origin)) == origin


@pytest.mark.parametrize("origin, why", [
    ("", "give the address"), ("http://nora.example", "it takes https"),
    ("http://192.168.1.4", "it takes https"), ("https://nora.example/panel", "path")])
async def test_no_link_is_made_for_an_address_where_no_passkey_can_be(
    example_config: Any, origin: str, why: str,
) -> None:
    with pytest.raises(CliError, match=why):
        await print_link(_reached_at(example_config, origin), "postgresql+asyncpg://unused")


async def test_no_link_is_made_where_nobody_signs_in(example_config: Any) -> None:
    for changed in ({"identity.backend": "file"}, {"api.public": PublicDoorConfig()}):
        with pytest.raises(CliError, match="nobody can sign in here"):
            address(_reached_at(example_config, "https://nora.example", **changed))


@pytest.mark.parametrize("status, body, there", [
    (200, {"passkey": True}, True), (200, {"hello": "a router"}, False),
    (503, {"error": "unavailable"}, False), (302, {}, False)])
async def test_only_her_own_door_counts_as_an_answer(
    aiohttp_server: Any, status: int, body: dict[str, Any], there: bool,
) -> None:
    async def _ways(_: web.Request) -> web.Response:
        return web.json_response(body, status=status, headers={"Location": "/"})

    app = web.Application()
    app.router.add_post("/v1/sign-in/ways", _ways)
    server = await aiohttp_server(app)
    assert await answers(str(server.make_url("")).rstrip("/")) is there


async def test_an_address_where_nothing_listens_is_no_answer() -> None:
    assert await answers("http://127.0.0.1:9") is False
