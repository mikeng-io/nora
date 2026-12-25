"""Integration: `nora passkeys` as the host runs it, on real Postgres, Kratos, Keto and Hydra."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import pytest

from nora.app import cli
from tests.integration.public_door_world import door_config, door_world, ory

pytestmark = pytest.mark.integration

__all__ = ["ory"]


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
