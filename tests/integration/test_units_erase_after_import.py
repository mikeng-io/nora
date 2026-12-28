"""A group is taken away where the groups are: in `policy.toml`, or once `nora registry import` has
run in the web app and nowhere else. The refusal says so, and doing it there is enough."""

from __future__ import annotations

import base64
from pathlib import Path
from urllib.parse import unquote

import pytest

from nora.app.units_cli import run_erase
from nora.config import load
from nora.domain.resource_registry import room_address, space_address, unit_address
from nora.people import RegistryFollower
from tests.infra.registry_desk import Desk, open_desk, said
from tests.infra.test_registry_follow import Installed, nora, without
from tests.infra.unit_rows import keep_files_in
from tests.unit.registry_shape import LAB, POLICY, discovery, file_policy

__all__ = ["nora"]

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


async def test_a_group_that_left_the_file_is_erased_and_the_rows_go_on_following_it(
    nora: Installed, clean_pg_url: str, tmp_path: Path, example_config_path: Path, capsys, caplog,
    monkeypatch,
) -> None:
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    monkeypatch.delenv("NORA_REDIS_URL", raising=False)
    keep_files_in(tmp_path / "data", example_config_path)
    cfg = load(example_config_path, require_secrets=False)

    async def erase() -> tuple[int, str]:
        cfg.policy_file.write_text(text)
        code = await run_erase(cfg, clean_pg_url, example_config_path, "lab-9", yes=True,
                               asked=lambda _: "lab-9")
        return code, capsys.readouterr().out

    async def start_again() -> None:
        policy = file_policy(nora.folder, text)
        await RegistryFollower(nora.record, lambda: policy, discovery())()

    await nora.reload.follow()
    text = POLICY.replace('[units.lab-9]\nname = "Lab"\n', "")
    for native in (LAB, f"{LAB}/100000000000000904", "120360000000000002@g.us",
                   "17800000000000001"):
        text = without(native, text)
    code, told = await erase()
    assert code == 1 and "still in it in the database" in told and "start Nora again" in told

    await start_again()
    code, told = await erase()
    assert code == 0, told
    assert {row.unit for row in (await nora.rooms()).values()} == {"friends", "club"}

    text = without("-1001000000002", text)
    await start_again()
    assert (await nora.rooms())["-1001000000002"].state == "removed"
    assert not caplog.records
