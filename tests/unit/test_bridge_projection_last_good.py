"""A publisher that cannot load its settings keeps the last good list for a while, loudly."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from aiohttp import ClientConnectorError, ClientSession

from nora import config
from nora.domain.admitted_senders import AdmittedSenders
from nora.platform.bridge import grants
from nora.platform.bridge.projection import KEEP_LAST_GOOD_SECONDS, ProjectionPublisher, run_fleet
from tests.unit.test_bridge_projection import (
    _POLICY,
    _POLICY_GUILD,
    _SIGNAL_ENABLED_LINE,
    ROOM_SIGNAL,
    _edit_config,
    _enable_discord,
    _publisher,
    _read,
    _sources,
    _write,
)

ROOT = Path(__file__).resolve().parents[2]


async def _published(root: Path, **kw: Any) -> tuple[ProjectionPublisher, bytes]:
    _sources(root)
    pub = _publisher(root, **kw)
    await pub.tick()
    assert ROOM_SIGNAL in _read(pub)["rooms"]
    return pub, pub.target.read_bytes()


def _text(path: Path) -> str:
    return path.read_text()


def _age(pub: ProjectionPublisher, seconds: float) -> None:
    path = pub.target.with_suffix(".last-good.json")
    proof = json.loads(path.read_text())
    _write(path, json.dumps(
        {**proof, "confirmed_ms": proof["confirmed_ms"] - int(seconds * 1000)}))


def _managed(path: Path) -> Any:
    cfg = config.load(path, require_secrets=False)
    return cfg.model_copy(update={
        "identity": cfg.identity.model_copy(update={"backend": "managed"})})


@pytest.mark.parametrize("broken", ["config.toml", "policy.toml", "identity.toml"])
async def test_a_restart_with_settings_that_do_not_load_keeps_the_last_good_list(
        example_config_path: Path, broken: str):
    root = example_config_path.parent
    _, good = await _published(root)
    _write(root / broken, "[broken")

    restarted = _publisher(root)
    await restarted.tick()

    assert restarted.target.read_bytes() == good
    assert not restarted.ready
    assert restarted.status()["ok"] is False
    assert restarted.status()["settings"] == "kept"


async def test_the_last_good_list_is_withheld_once_its_time_is_over(example_config_path: Path):
    root = example_config_path.parent
    first, good = await _published(root)
    _write(example_config_path, "[broken")
    restarted = _publisher(root)
    _age(first, KEEP_LAST_GOOD_SECONDS - 600)
    await restarted.tick()
    assert restarted.target.read_bytes() == good

    _age(first, 601)
    await restarted.tick()

    withheld = _read(restarted)
    assert (withheld["enabled"], withheld["rooms"]) == (False, [])
    assert withheld["access_unknown"] == "settings_unloaded"


async def test_a_list_for_another_account_is_not_kept(example_config_path: Path):
    root = example_config_path.parent
    await _published(root)
    _write(example_config_path, "[broken")
    other = _publisher(root, account_key="another-leg")
    await other.tick()
    assert _read(other)["access_unknown"] == "settings_unloaded"


async def test_managed_grants_that_cannot_be_read_are_denied_at_once(example_config_path: Path):
    root = example_config_path.parent
    await _published(root)  # a list from before the switch proves nothing either
    _write(root / "policy.toml", "[broken")
    up = [True]

    async def read(_cfg: Any, _policy: Any, _platform: str) -> AdmittedSenders:
        if not up[-1]:
            raise ConnectionError
        return AdmittedSenders(rooms={ROOM_SIGNAL: ("+85290000101",)}, direct=())

    managed = _publisher(root, config_loader=_managed, read_senders=read)
    await managed.tick()
    assert _read(managed)["access_unknown"] == "settings_unloaded"

    _write(root / "policy.toml", _POLICY)
    await managed.tick()
    good = _read(managed)
    assert good["room_receipt_senders"][ROOM_SIGNAL] == ["+85290000101"]  # not the file's grants
    assert good["dm_allowed_senders"] == [] and managed.ready

    up.append(False)
    await managed.tick()
    assert _read(managed)["access_unknown"] == "grants_unreadable"
    assert (_read(managed)["rooms"], managed.ready) == ([], False)
    up.append(True)
    await managed.tick()
    assert _read(managed) | {"generated_ms": 0} == good | {"generated_ms": 0}
    _write(example_config_path, "[broken")
    restarted = _publisher(root)  # what it published while managed is no last good list
    await restarted.tick()
    assert _read(restarted)["access_unknown"] == "settings_unloaded"


async def test_a_grant_store_that_never_answers_leaves_no_old_list_standing(
        example_config_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = example_config_path.parent
    _sources(root)
    answers = [True]

    async def read(_cfg: Any, _policy: Any, _platform: str) -> AdmittedSenders:
        if not answers[-1]:
            await asyncio.Event().wait()
        return AdmittedSenders(rooms={}, direct=())

    pub = _publisher(root, config_loader=_managed, read_senders=read)
    await pub.tick()
    assert ROOM_SIGNAL in _read(pub)["rooms"]
    answers.append(False)
    monkeypatch.setattr(grants, "_ANSWER_SECONDS", 0.01)
    async with asyncio.timeout(5):
        await pub.tick()
    assert _read(pub)["access_unknown"] == "grants_unreadable"


async def test_with_managed_grants_it_is_not_ready_before_they_have_answered(
        example_config_path: Path):
    root = example_config_path.parent
    _sources(root)
    asked, answer = asyncio.Event(), asyncio.Event()

    async def read(_cfg: Any, _policy: Any, _platform: str) -> AdmittedSenders:
        asked.set()
        await answer.wait()
        return AdmittedSenders(rooms={}, direct=())

    pub = _publisher(root, config_loader=_managed, read_senders=read)
    tick = asyncio.create_task(pub.tick())
    await asyncio.wait_for(asked.wait(), 10)
    assert not pub.ready
    answer.set()
    await tick
    assert pub.ready


async def test_grants_that_come_back_are_asked_for_again_before_the_next_tick(
        example_config_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = example_config_path.parent
    _sources(root)
    monkeypatch.setattr(grants, "POLL_SECONDS", 3600.0)
    seen: list[str | None] = []

    async def read(_cfg: Any, _policy: Any, _platform: str) -> AdmittedSenders:
        seen.append(_read(pub).get("access_unknown") if pub.target.exists() else None)
        if len(seen) < 3:
            raise ConnectionError
        return AdmittedSenders(rooms={}, direct=())

    pub = _publisher(root, config_loader=_managed, read_senders=read)
    tick, back = pub.tick, asyncio.Event()

    async def watched() -> None:
        await tick()
        if pub.ready:
            back.set()

    monkeypatch.setattr(pub, "tick", watched)
    task = asyncio.create_task(pub.run())
    try:
        await asyncio.wait_for(back.wait(), 20)
        assert "access_unknown" not in _read(pub)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    # Denied from the first failure on, not only once the retries are over.
    assert seen == [None, "grants_unreadable", "grants_unreadable"]


async def test_grants_that_stay_away_are_asked_for_with_each_tick_again():
    now = [100.0]

    async def read(*_: Any) -> AdmittedSenders:
        raise ConnectionError

    reader = grants.ManagedGrants("signal", read, clock=lambda: now[0])
    assert reader.pause() == grants.POLL_SECONDS
    await reader.senders(None, None)
    assert reader.pause() == 0.25
    now[0] += 5
    await reader.senders(None, None)
    assert reader.pause() == grants.POLL_SECONDS


async def test_a_list_without_its_servers_rooms_is_not_confirmed(example_config_path: Path):
    root = example_config_path.parent
    _sources(root, policy=_POLICY_GUILD)
    _enable_discord(example_config_path)
    away = _publisher(root, platform="discord", bridge_url="http://127.0.0.1:1")
    await away.tick()
    await away.close()
    assert _read(away)["rooms"] == []
    _write(example_config_path, "[broken")
    restarted = _publisher(root, platform="discord")
    await restarted.tick()
    assert _read(restarted)["access_unknown"] == "settings_unloaded"


async def _status(session: ClientSession, port: int, route: str) -> int:
    async with asyncio.timeout(10):
        while True:
            try:
                async with session.get(f"http://127.0.0.1:{port}{route}") as resp:
                    return resp.status
            except ClientConnectorError:
                await asyncio.sleep(0.05)


@pytest.mark.parametrize("fleet", [True, False])
async def test_ready_is_refused_until_the_settings_load(
        example_config_path: Path, unused_tcp_port: int, fleet: bool):
    root = example_config_path.parent
    _sources(root)
    settings = [root / "absent.toml"]
    pub = _publisher(
        root, config_loader=lambda _: config.load(settings[-1], require_secrets=False))
    task = asyncio.create_task(run_fleet([pub], health_port=unused_tcp_port) if fleet
                               else pub.run(health_port=unused_tcp_port))
    try:
        async with ClientSession() as session:
            assert await _status(session, unused_tcp_port, "/live") == 200
            assert await _status(session, unused_tcp_port, "/ready") == 503
            settings.append(example_config_path)
            await pub.tick()
            assert await _status(session, unused_tcp_port, "/ready") == 200
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_the_container_is_healthy_only_when_its_settings_loaded():
    service = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    assert service["bridge-projection"]["healthcheck"]["test"][-1].endswith(":8091/ready")


#: A file that reads well and allows nothing: an editor's empty save, a botched copy, or the
#: units kept and every room gone.
_EMPTIED = ['default = "deny"\n', "", 'default = "deny"\n[units.home]\nworkspace = "home"\n']


@pytest.mark.parametrize("emptied", _EMPTIED)
async def test_an_emptied_policy_takes_no_room_from_a_running_publisher(
        example_config_path: Path, emptied: str):
    root = example_config_path.parent
    pub, good = await _published(root)
    _write(root / "policy.toml", emptied)

    await pub.tick()

    assert pub.target.read_bytes() == good
    assert pub.status()["ok"] is False


def _said_emptied(caplog: pytest.LogCaptureFixture) -> int:
    return sum("lists no conversation and an earlier list had rooms" in r.getMessage()
               for r in caplog.records)


def _withheld_for_the_file(pub: ProjectionPublisher) -> bool:
    listed = _read(pub)
    return (listed.get("access_unknown"), listed["rooms"], pub.ready) == (
        "settings_unloaded", [], False)


@pytest.mark.parametrize("emptied", _EMPTIED)
async def test_a_publisher_started_on_an_emptied_policy_keeps_the_rooms_for_a_day(
        example_config_path: Path, emptied: str, caplog: pytest.LogCaptureFixture):
    root = example_config_path.parent
    first, good = await _published(root)
    _write(root / "policy.toml", emptied)

    restarted = _publisher(root)
    await restarted.tick()
    await restarted.tick()

    assert restarted.target.read_bytes() == good
    assert not restarted.ready and "lists no room" in restarted.unready
    assert (restarted.status()["ok"], restarted.status()["policy_emptied"]) == (False, True)
    assert _said_emptied(caplog) == 2  # on every tick, not once
    _age(first, KEEP_LAST_GOOD_SECONDS + 600)
    await restarted.tick()
    assert _withheld_for_the_file(restarted)
    again = _publisher(root)  # what is on disk has no room left, and it still knows there were
    await again.tick()
    await again.tick()
    assert _withheld_for_the_file(again)
    _write(root / "policy.toml", _POLICY)
    await again.tick()  # the mended file is loaded without a restart
    assert again.ready and again.status()["policy_emptied"] is False
    assert ROOM_SIGNAL in _read(again)["rooms"]


async def test_a_managed_publisher_started_on_an_emptied_policy_is_unready(
        example_config_path: Path, caplog: pytest.LogCaptureFixture):
    root = example_config_path.parent

    async def read(_cfg: Any, _policy: Any, _platform: str) -> AdmittedSenders:
        return AdmittedSenders(rooms={ROOM_SIGNAL: ("+85290000101",)}, direct=())

    await _published(root, config_loader=_managed, read_senders=read)
    _write(root / "policy.toml", _EMPTIED[0])

    for restarted in (_publisher(root, config_loader=_managed, read_senders=read),
                      _publisher(root, config_loader=_managed, read_senders=read)):
        await restarted.tick()
        await restarted.tick()
        assert _withheld_for_the_file(restarted)
    assert _said_emptied(caplog) == 4


async def test_a_list_published_before_rooms_were_remembered_still_counts(
        example_config_path: Path):
    root = example_config_path.parent
    first, _ = await _published(root)
    first.target.with_suffix(".had-rooms").unlink()  # as an earlier release left the volume
    _write(root / "policy.toml", _EMPTIED[0])
    _age(first, KEEP_LAST_GOOD_SECONDS + 600)

    restarted = _publisher(root)
    await restarted.tick()
    assert _withheld_for_the_file(restarted)
    await restarted.tick()
    assert _withheld_for_the_file(restarted)


async def test_switching_the_platform_off_takes_the_rooms_an_emptied_policy_would_not(
        example_config_path: Path):
    root = example_config_path.parent
    await _published(root)
    on = _text(example_config_path)
    _write(root / "policy.toml", _EMPTIED[0])
    _edit_config(example_config_path, **{_SIGNAL_ENABLED_LINE: "enabled = false"})

    off = _publisher(root)
    await off.tick()
    assert (_read(off)["enabled"], _read(off)["rooms"], off.ready) == (False, [], True)

    _write(example_config_path, on)  # on again, the file still empty: not a list that denies
    back = _publisher(root)
    await back.tick()
    assert _withheld_for_the_file(back)


async def test_a_policy_file_that_is_gone_keeps_the_last_good_list(example_config_path: Path):
    root = example_config_path.parent
    _, good = await _published(root)
    (root / "policy.toml").unlink()

    restarted = _publisher(root)
    await restarted.tick()

    assert restarted.target.read_bytes() == good and not restarted.ready


async def test_a_first_set_up_that_allows_nothing_is_published_as_it_is(
        example_config_path: Path):
    root = example_config_path.parent
    _sources(root, policy=_EMPTIED[0])
    pub = _publisher(root)

    await pub.tick()
    await pub.tick()
    again = _publisher(root)
    await again.tick()

    for listed in (pub, again):
        assert (_read(listed)["rooms"], listed.status()["policy_emptied"]) == ([], False)
        assert "access_unknown" not in _read(listed)
