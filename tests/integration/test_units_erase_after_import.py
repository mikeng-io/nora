"""Once `nora registry import` has run, a group is taken away in the web app and nowhere else: the
refusal says so, and doing it there is enough."""

from __future__ import annotations

import base64
from pathlib import Path
from urllib.parse import unquote

import pytest

from nora.app.units_cli import run_erase
from nora.config import load
from nora.domain.resource_registry import room_address, space_address, unit_address
from tests.infra.registry_desk import Desk, open_desk, said
from tests.infra.unit_rows import keep_files_in

pytestmark = pytest.mark.asyncio


async def _take_away(desk: Desk, unit: str) -> None:
    """Every server, with which its rooms go, and then each room that lies in none."""
    rows = await desk.record.read()
    for row, address in (*((row, space_address) for row in rows.spaces),
                         *((row, room_address) for row in rows.rooms if row.space_key is None)):
        if row.unit_key == unit:
            platform, _, native = row.key.partition("/")
            assert said(await desk.ask(
                "top", "remove_resource", subject=address(platform, unquote(native)),
                confirmed=True)) == ("complete", None), row.key


async def test_a_group_of_the_database_is_erased_once_the_web_app_took_it_away(
    clean_pg_url: str, tmp_path: Path, aiohttp_client, example_config_path: Path, capsys,
    monkeypatch,
) -> None:
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    monkeypatch.delenv("NORA_REDIS_URL", raising=False)
    keep_files_in(tmp_path / "data", example_config_path)
    cfg = load(example_config_path, require_secrets=False)

    async def erase() -> tuple[int, str]:
        code = await run_erase(cfg, clean_pg_url, example_config_path, "club", yes=True,
                               asked=lambda _: "club")
        return code, capsys.readouterr().out

    async with open_desk(clean_pg_url, tmp_path, aiohttp_client) as desk:
        # The files name none of it any more.
        cfg.policy_file.write_text("")
        code, told = await erase()
        assert code == 1 and "still in it in the database" in told and "Manage" in told

        await _take_away(desk, "club")
        code, told = await erase()

        assert code == 0, told
        rows = await desk.record.read()
        assert not [row for row in (*rows.rooms, *rows.spaces) if row.unit_key == "club"]
        assert [row.key for row in rows.units if row.key == "club"] == []
        # A process that runs sees it, and the other groups are there.
        await desk.services.topology.refresh()
        assert await desk.shown("top", unit_address("club")) is None
        assert await desk.shown("top", unit_address("friends")) is not None
        assert "nothing is held of club" in (await erase())[1]
