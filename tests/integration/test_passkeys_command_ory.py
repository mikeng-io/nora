"""Integration: `nora passkeys` as the host runs it, on real Postgres, Kratos, Keto and Hydra."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.__main__ import build_parser
from nora.app import cli
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.people import KratosSessionOpener
from nora.people.app.host_proofs import waiting_code
from tests.builders import override_config
from tests.infra.signed_gateway import Call, Gateway
from tests.integration.own_proofs_world import ORIGIN, Browser, add_passkey, sign_in_with
from tests.integration.public_door_world import POLICY, door_config, door_world, ory
from tests.integration.test_signed_gateway_ory import SETTINGS, region_gateway
from tests.unit.s3_wire import REGION

pytestmark = pytest.mark.integration

__all__ = ["ory", "region_gateway"]


async def test_the_commands_answer_for_a_person_who_manages(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    monkeypatch.setattr(cli, "_config", lambda _: cfg)
    parser = argparse.ArgumentParser()
    cli.add_subcommands(parser.add_subparsers(), argparse.ArgumentParser(add_help=False))

    async def _run(*said: str) -> str:
        args = parser.parse_args(["passkeys", *said])
        assert await args.func(args) == 0
        return capsys.readouterr().out

    async with door_world(cfg, clean_pg_url) as world:
        assert await _run("show", "Door Person") == "Door Person has set up none\n"
        code = (await _run("code", world.person, "--by", "Door Person")).splitlines()[0]
        assert len(code) == 11 and code[5] == "-"
        status, _ = await world.get("/v1/management/sessions", headers=world.headers)
        assert status == 401  # signed out everywhere
        with pytest.raises(cli.CliError, match="signed out everywhere"):
            await _run("remove", world.person, "passkey:none", "--by", world.person)


def _command(config: Path, *said: str) -> argparse.Namespace:
    """`nora passkeys …` for a stack, as typed on the operator's machine beside their files."""
    (config.parent / "policy.toml").write_text(POLICY, encoding="utf-8")
    return build_parser().parse_args(
        ["--config", str(config), "passkeys", *said, "--region", REGION,
         "--kratos-admin-url", SETTINGS.kratos_admin_url,
         "--kratos-public-url", SETTINGS.kratos_public_url])


async def test_a_code_made_on_the_operators_machine_is_taken_by_the_stacks_door(
    example_config: Any, example_config_path: Path, tmp_path: Path, ory: Any,
    region_gateway: Gateway, clean_pg_url: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The operator's files name neither the stack's sign-in service nor its database."""
    (tmp_path / "stack").mkdir()
    door = door_config(example_config, tmp_path / "stack", ory, portal_origin=ORIGIN)
    door = override_config(door, {"identity.managed": SETTINGS})
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)

    async def _run(*said: str) -> str:
        region_gateway.let_in.clear()
        args = _command(example_config_path, *said)
        assert await args.func(args) == 0
        return capsys.readouterr().out

    async with door_world(door, clean_pg_url) as world, aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar()) as http:
        code = (await _run("code", world.person, "--by", world.person)).splitlines()[0]
        assert region_gateway.doors() == {"kratos-admin"}
        opener = KratosSessionOpener(public=KratosPublicClient(http, ory.kratos_public),
                                     admin=KratosClient(http, ory.kratos_admin))
        _, opened = await opener.open_session(external_id=world.person)  # signs in once more
        assert opened is not None
        browser = Browser(http, world.base, opened.token)
        assert (await browser.step("proof", kind="host_code", code=code))[0] == 200
        device = await add_passkey(browser)
        shown = (await _run("show", world.person)).split()
        assert shown[1] == "passkey", shown
        said = await _run("remove", world.person, shown[0], "--by", world.person)
        assert said == "removed; Door Person is signed out everywhere\n"
        assert "kratos-public" in region_gateway.doors()  # it went where the flags said
        assert (await sign_in_with(Browser(http, world.base), device))[0] != 200
    assert region_gateway.refused == []


async def test_a_role_the_gateway_turns_away_gets_no_code(
    example_config: Any, example_config_path: Path, tmp_path: Path, ory: Any,
    region_gateway: Gateway, clean_pg_url: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "stack").mkdir()
    door = door_config(example_config, tmp_path / "stack", ory)
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)

    async def _forbidden(_door: str, _rest: str, _call: Call) -> web.Response:
        return web.json_response({"message": "Forbidden"}, status=403)

    async with door_world(door, clean_pg_url) as world:
        region_gateway.behind = _forbidden
        args = _command(example_config_path, "code", world.person, "--by", world.person)
        with pytest.raises(cli.CliError, match="could not be finished"):
            await args.func(args)
        bindings = world.process.parts.shared.managed.bindings
        assert await waiting_code(bindings, world.person, now=datetime.now(UTC)) is None
        assert (await world.get("/v1/management/sessions", headers=world.headers))[0] == 200
    assert capsys.readouterr().out == ""
