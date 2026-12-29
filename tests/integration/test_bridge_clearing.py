"""Clearing in whole bridges, and the count of what only a bridge holds
(docs/design/platform/README.md, «What a bridge keeps»)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
import sys
import time
import zlib
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from io import BytesIO
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from PIL import Image
from sqlalchemy.ext.asyncio import create_async_engine

from nora.__main__ import build_parser
from nora.app import bridges_cli
from nora.app.bridges_cli import Files, Slot
from nora.domain.media import (
    HANDLE_CHARS,
    MediaRef,
    body_with_handles,
    label_for,
    placeholder_suffix,
)
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.blobs.filesystem import FilesystemBlobStore
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.ingest.exif import strip_exif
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
    refusing_discord: str,
) -> None:
    _write_config(example_config_path, tmp_path / "config.toml")
    env, argv = _compose_run(
        clean_pg_url, _redis_url(_redis_container), tmp_path,
        service="discord-bridge", entry=DISCORD_ENTRY, needs_config_mount=True)
    env["DISCORD_API_BASE"] = refusing_discord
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
    platform: str = "signal", more: dict[str, Any] | None = None,
) -> None:
    async with store._engine.begin() as conn:
        event, _ = await store.register_event(
            conn, event_id=name, platform=platform, account_key="example", source_key=name,
            source_digest=canonical_digest(name), kind="message", stream="s", stream_id=name,
            conversation_id="room", conversation_type="group", sender_id="sender",
            received_ms=1, queued_ms=1, time_quality="upstream", admission_rev=1,
            payload={"envelope": {
                "message": {"media": [{"platform_id": key} for key in files]}, **(more or {})}})
        if stored is not None:
            labels = (label_for(MediaRef(platform_id="x", media_type="image/jpeg")),) * len(stored)
            words = body_with_handles(placeholder_suffix(labels), labels, tuple(
                "a" * HANDLE_CHARS if one else "" for one in stored))
            await store.patch_event(conn, event, {"handoff": {"message": {"body": words}}})


DAY = 24 * 3600
NOW = 1_000 * DAY


def _file(path: Path, data: bytes, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (NOW - days * DAY,) * 2)
    return path


def _photo() -> bytes:
    exif, out = Image.Exif(), BytesIO()
    exif[271] = "a made-up camera"
    Image.new("RGB", (8, 8), "red").save(out, format="JPEG", exif=exif)
    return out.getvalue()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _count(folders: tuple[Path, ...], slots: list[Slot], held: set[str]) -> Files:
    async def has(sha256: str) -> bool:
        return sha256 in held

    noted = {*held, "abcdef" + "0" * 58}  # she took a note of it, and the file is gone
    return await bridges_cli.count_files(folders, slots=slots, noted=noted, has=has, now=NOW)


async def test_every_file_of_a_folder_is_hers_lost_or_not_to_be_placed(tmp_path: Path) -> None:
    ours, theirs = tmp_path / "bridge", tmp_path / "client"
    photo, other = _photo(), _digest(b"as an earlier version stored it")
    held = {_digest(b"stored"), _digest(strip_exif(photo, "image/jpeg")), other}
    assert _digest(photo) not in held
    _file(ours / "stored", b"stored", 100)
    _file(ours / "photo", photo, 100)
    _file(ours / "changed.bin", b"stored in other bytes", 100)
    _file(ours / "changed.json", b"a note of the bridge", 100)
    _file(ours / "said to be stored", b"but it is not there", 40)
    _file(ours / "lost", b"1234", 100)
    _file(theirs / "the same.jpg", b"1234", 20)
    _file(ours / "nobody knows it", b"12", 1)

    found = await _count((ours, theirs), [
        Slot(frozenset({"changed"}), other[:HANDLE_CHARS]),
        Slot(frozenset({"said to be stored"}), "abcdef"),
        Slot(frozenset({"of the platform", "lost"}), ""),
        Slot(frozenset({"never fetched"}), ""), Slot(frozenset({"stored"}), ""),
    ], held)

    assert (found.hers, found.changed, found.nowhere, found.unread) == (2, 1, 1, 0)
    assert found.lost == {"7 to 30 days": [1, 4], "30 to 90 days": [1, 19]}
    assert found.unplaced == {"under 7 days": [1, 2]}


async def test_an_attachment_is_known_by_its_place_and_by_every_name_it_had(store) -> None:
    await _arrival(store, "two", ["first", "second"], [True, False])
    await _arrival(store, "again", ["first"], [True])
    await _arrival(store, "never recorded", ["third"], None)
    # As Instagram's bridge once told it: Nora asked for the first name, the file has the others.
    await _arrival(store, "other name", [], [False], more={"message": {"media": [
        {"platform_id": "of-instagram", "attachment_key": "att-1"}]},
        "attachments": [{"key": "att-1"}]})
    await _arrival(store, "only beside", [], None, more={"attachments": [{"key": "att-2"}]})

    slots = [(sorted(slot.names), bool(slot.handle)) for _, *said in
             await store.arrivals_with_files() for slot in bridges_cli.slots_of(*said)]

    assert sorted(slots) == [
        (["att-1", "of-instagram"], False), (["att-2"], False), (["first"], True),
        (["first"], True), (["second"], False), (["third"], False)]


def test_a_message_is_counted_that_nora_has_no_record_of(tmp_path: Path) -> None:
    def line(source: str, days: float, crc: str = "d") -> bytes:
        said = json.dumps({"envelope": {
            "source_key": source, "received_ms": (NOW - days * DAY) * 1000}}).encode()
        return f"{len(said)} {zlib.crc32(said):{crc}} ".encode() + said + b"\n"

    journal = tmp_path / "x.jsonl"
    journal.write_bytes(
        line("known", 100) + line("lost", 100) + line("lost", 100) + line("lost too", 40, "08x")
        + b'2 1 {"enqueued":{}}\n' + b"damaged\n" + line("being written", 1)[:-1])

    found = bridges_cli.count_messages(journal, known={canonical_digest("known")}, now=NOW)

    assert (found.hers, found.unread) == (1, 1)
    assert {age: count for age, (count, _) in found.lost.items()} == {
        "over 90 days": 1, "30 to 90 days": 1}


def test_the_count_looks_where_the_bridges_keep_their_files() -> None:
    services = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())["services"]
    for platform, places in bridges_cli._FOLDERS.items():
        if (service := services.get(f"{platform}-bridge")) is None:
            continue
        env = dict(one.split("=", 1) for one in service["environment"])
        inside = {there: here.removeprefix("./state/") for here, there, *_ in (
            one.split(":") for one in service["volumes"] if one.startswith("./state/"))}
        journal = PurePosixPath(env["NORA_BRIDGE_JOURNAL"])
        for path, wanted in (
                (journal, f"bridge/{platform}/journal/{platform}.jsonl"),
                (PurePosixPath(env.get("NORA_BRIDGE_ATTACH_DIR") or journal.parent / "attachments"),
                 places[0])):
            root = next(one for one in inside if path.is_relative_to(one))
            assert str(inside[root] / path.relative_to(root)) == wanted


async def _command(*words: str) -> int:
    args = build_parser().parse_args(words)
    return int(await args.func(args))


async def test_the_command_counts_changes_nothing_and_fails_where_a_place_is_missing(
        store, clean_pg_url, example_config_path, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)
    await _arrival(store, "lost", ["a"], [False])
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    config = example_config_path.read_text()
    assert 'data_dir = "~/workspace/nora/data"' in config
    example_config_path.write_text(
        config.replace('data_dir = "~/workspace/nora/data"', f'data_dir = "{tmp_path / "data"}"'))
    hers = FilesystemBlobStore(tmp_path / "data" / "media", cipher=BlobCipher(b"k" * 32))
    await hers.put(data=b"bridge/signal/attachments/hers")
    state = tmp_path / "state"
    ages = {"bridge/signal/attachments/a": 1, "bridge/signal/attachments/hers": 400,
            "signal-cli/attachments/b.jpg": 400}
    for name, days in ages.items():
        os.utime(_file(state / name, name.encode(), 0), (time.time() - days * DAY,) * 2)
    before = {path: path.stat().st_mtime_ns for path in state.rglob("*")}

    words = ("bridges", "only-copies", "--config", str(example_config_path), "--state", str(state))
    assert await _command(*words) == 1
    said = capsys.readouterr().out
    assert "signal: NOT COUNTED WHOLE, 1 of its places are not there" in said
    assert said.splitlines()[1:] == [
        "signal, files only its bridge has:",
        "  arrived, and Nora could not store them: 1 (under 7 days: 1, 0.0 MB)",
        "  can't be placed: 1 (over 90 days: 1, 0.0 MB)",
        "  Nora has 1 others, and 0 in other bytes; 0 that arrived are nowhere"]
    assert {path: path.stat().st_mtime_ns for path in state.rglob("*")} == before

    (state / "bridge/signal/journal").mkdir()
    (state / "bridge/signal/journal/signal.jsonl").touch()
    assert await _command(*words) == 0
