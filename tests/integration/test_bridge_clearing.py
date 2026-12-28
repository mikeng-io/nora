"""Clearing in whole bridges, and the count of what only a bridge holds
(docs/design/platform/README.md, «What a bridge keeps»)."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from nora.__main__ import build_parser
from nora.app import bridges_cli
from nora.domain.media import (
    HANDLE_CHARS,
    MediaRef,
    body_with_handles,
    label_for,
    placeholder_suffix,
)
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.platform.bridge import clearing
from nora.platform.bridge.envelope import canonical_digest
from tests.bridge_worlds import SignalWorld, TelegramWorld, signal_wrapper
from tests.integration.test_bridge_entry_smoke import (
    DISCORD_ENTRY,
    REPO_ROOT,
    _compose_run,
    _redis_url,
    _write_config,
)
from tests.ports import lease_port

pytestmark = pytest.mark.integration


async def _until(so: Callable[[], bool], what: str) -> None:
    for _ in range(1500):
        if so():
            return
        await asyncio.sleep(0.02)
    pytest.fail(f"never: {what}")


def _old(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"generated")
    os.utime(path, (1, 1))
    return path


def _looks_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clearing, "FIRST_LOOK_SECONDS", 0.0)
    monkeypatch.setattr(clearing, "LOOK_SECONDS", 0.05)  # it may come before the journal is ready


async def _ended(running: asyncio.Task[Any]) -> None:
    running.cancel()
    with suppress(asyncio.CancelledError):
        await running


async def test_signals_bridge_clears_its_own_folder_and_signal_clis(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrapper = signal_wrapper()

    async def _daemon(*_args: str) -> Any:
        gone = asyncio.Event()
        return SimpleNamespace(terminate=gone.set, kill=gone.set, wait=gone.wait)

    monkeypatch.setattr(wrapper.asyncio, "create_subprocess_exec", _daemon)
    _looks_at_once(monkeypatch)
    async with SignalWorld(clean_pg_url, tmp_path) as world:
        await world.start()
        cfg = replace(world.bridge.cfg, port=lease_port(), download_dir=tmp_path / "signal-cli")
        old = [_old(cfg.attach_dir / "taken"), _old(cfg.download_dir / "downloaded.jpg")]
        cfg.journal_path.with_name(clearing.ALLOWED).touch()
        running = asyncio.create_task(wrapper.run(cfg))
        await _until(lambda: not any(path.exists() for path in old), "both folders are cleared")
        await _ended(running)


def test_signal_clis_folder_is_where_its_own_setting_puts_it(monkeypatch) -> None:
    for name, value in (("NORA_BRIDGE_ACCOUNT_KEY", "acct-1"), ("SIGNAL_ACCOUNT", "+1"),
                        ("NORA_BRIDGE_INTAKE_URL", "http://nora.invalid"),
                        ("NORA_BRIDGE_INTAKE_CREDENTIAL", "made-up"), ("DATABASE_URL", "x"),
                        ("NORA_BRIDGE_JOURNAL", "/data/bridge/journal/signal.jsonl"),
                        ("NORA_BRIDGE_CORRELATION_KEY", "ab"), ("XDG_DATA_HOME", "/data")):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("NORA_REDIS_URL", raising=False)
    assert signal_wrapper().BridgeConfig.from_env().download_dir == Path(
        "/data/signal-cli/attachments")


async def test_telegrams_bridge_clears(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "telegram_bridge_entry", REPO_ROOT / "deploy/telegram-bridge/entry.py")
    assert spec is not None and spec.loader is not None
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    _looks_at_once(monkeypatch)
    async with TelegramWorld(clean_pg_url, tmp_path) as world:
        await world.start()
        cfg = replace(world.bridge.cfg, port=lease_port())
        running = asyncio.create_task(entry.run(cfg, {}))
        await _until(cfg.journal_path.with_name(clearing.ALLOWED).exists,
                     "a new installation allows itself to clear")
        await _ended(running)


async def test_discords_bridge_clears(
    clean_pg_url: str, _redis_container: Any, tmp_path: Path, example_config_path: Path,
) -> None:
    _write_config(example_config_path, tmp_path / "config.toml")
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="discord-bridge", entry=DISCORD_ENTRY, needs_config_mount=True)
    old = _old(Path(env["NORA_BRIDGE_ATTACH_DIR"]) / "taken")
    journal = Path(env["NORA_BRIDGE_JOURNAL"])
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.with_name(clearing.ALLOWED).touch()
    at_once = ("import runpy, sys; from nora.platform.bridge import clearing; "
               "clearing.FIRST_LOOK_SECONDS = 0.0; clearing.LOOK_SECONDS = 0.05; "
               "sys.argv = sys.argv[1:]; "
               "runpy.run_path(sys.argv[0], run_name='__main__')")
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", at_once, *argv[1:], cwd=REPO_ROOT, env=env,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await _until(lambda: not old.exists(), "its folder is cleared")
    finally:
        process.kill()
        await process.wait()


@pytest.fixture
async def store(clean_pg_url: str) -> Any:
    store = SqlBridgeStore(create_async_engine(clean_pg_url))
    yield store
    await store._engine.dispose()


async def _arrival(
    store: SqlBridgeStore, name: str, files: list[str], stored: list[bool] | None, *,
    platform: str = "signal",
) -> None:
    async with store._engine.begin() as conn:
        event, _ = await store.register_event(
            conn, event_id=name, platform=platform, account_key="example", source_key=name,
            source_digest=canonical_digest(name), kind="message", stream="s", stream_id=name,
            conversation_id="room", conversation_type="group", sender_id="sender",
            received_ms=1, queued_ms=1, time_quality="upstream", admission_rev=1,
            payload={"envelope": {"message": {"media": [{"platform_id": key} for key in files]}}})
        if stored is not None:
            labels = (label_for(MediaRef(platform_id="x", media_type="image/jpeg")),) * len(stored)
            words = body_with_handles(placeholder_suffix(labels), labels, tuple(
                "a" * HANDLE_CHARS if one else "" for one in stored))
            await store.patch_event(conn, event, {"handoff": {"message": {"body": words}}})


async def test_only_files_that_nora_could_not_store_and_the_bridge_holds_are_counted(
        store) -> None:
    await _arrival(store, "stored", ["a"], [True])
    await _arrival(store, "lost", ["b"], [False])
    await _arrival(store, "one of two lost", ["c", "d"], [True, False])
    await _arrival(store, "stored another time", ["a"], [False])
    await _arrival(store, "never recorded", ["e"], None)
    await _arrival(store, "nowhere", ["f"], [False])
    await _arrival(store, "without a file", [], None)
    await _arrival(store, "not told", ["g"], [False], platform="discord")
    asked: list[str] = []

    async def holds(platform: str, key: str) -> bool | None:
        asked.append(key)
        return None if platform == "discord" else key != "f"

    found = await bridges_cli.count(store, holds)
    signal, discord = found["signal"], found["discord"]
    assert (len(signal.only_bridge), signal.nobody, signal.unknown) == (3, 1, 0)
    assert (len(discord.only_bridge), discord.nobody, discord.unknown) == (0, 0, 1)
    assert "a" not in asked, "a file Nora has is asked for nowhere"


async def _command(*words: str) -> int:
    args = build_parser().parse_args(words)
    return int(await args.func(args))


async def test_the_command_counts_and_fails_where_no_bridge_answers(
        store, clean_pg_url, example_config_path, monkeypatch, capsys) -> None:
    await _arrival(store, "lost", ["b", "c"], [False, True])
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)
    assert await _command("bridges", "only-copies", "--config", str(example_config_path)) == 1
    assert capsys.readouterr().out == (
        "signal: 0 files that only its bridge holds, 0 that neither it nor Nora holds, 1 it did not"
        " say\n")
