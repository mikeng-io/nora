"""A publisher that starts while a bridge cannot be asked: a server that is admitted whole and was
never read is not a server without rooms."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from nora.domain.admitted_senders import AdmittedSenders
from nora.platform.bridge.projection import ProjectionPublisher
from tests.unit.test_bridge_projection import (
    _POLICY_GUILD,
    GUILD_CHAN_A,
    GUILD_ID,
    _bridge_server,
    _enable_discord,
    _publisher,
    _read,
    _sources,
    _write,
)
from tests.unit.test_bridge_projection_last_good import _managed

ROOM = f"{GUILD_ID}/{GUILD_CHAN_A}"
STATE: dict[str, Any] = {"primary": "1", "channels": {GUILD_ID: {GUILD_CHAN_A: "general"}}}
AWAY = "http://127.0.0.1:1"
POLICY = _POLICY_GUILD.replace(
    "[[conversations]]", '[dm]\npersons = ["miles"]\n\n[[conversations]]') + 'unit = "friends"\n'


@asynccontextmanager
async def _restarted(config: Path, **kw: Any) -> AsyncIterator[ProjectionPublisher]:
    """A publisher that wrote a confirmed list, and the next process, before its first tick."""
    _sources(config.parent, policy=POLICY)
    _enable_discord(config)
    runner, base = await _bridge_server(dict(STATE))
    first = _publisher(config.parent, platform="discord", bridge_url=base)
    await first.tick()
    assert _read(first)["rooms"] == [ROOM]
    await first.close()
    await runner.cleanup()
    later = _publisher(config.parent, platform="discord", **{"bridge_url": AWAY, **kw})
    try:
        yield later
    finally:
        await later.close()


@pytest.mark.parametrize("credential", ["its-own", ""])
async def test_with_no_list_before_it_says_that_nobody_knows(
    example_config_path: Path, credential: str,
) -> None:
    """A bridge out of reach makes it stale; only a missing setting makes it unready."""
    _sources(example_config_path.parent, policy=POLICY)
    _enable_discord(example_config_path)
    pub = _publisher(example_config_path.parent, platform="discord", bridge_url=AWAY,
                     credential=credential)
    await pub.tick()
    assert (_read(pub)["rooms"], _read(pub)["access_unknown"]) == ([], "server_unread")
    assert (pub.unready or "").startswith(
        "" if credential else "DISCORD_BRIDGE_PROJECTION_CREDENTIAL is not set")
    assert pub.ready is bool(credential)
    await pub.close()


@pytest.mark.parametrize("credential", ["its-own", ""])
async def test_the_confirmed_list_stays_until_the_server_is_read(
    example_config_path: Path, credential: str,
) -> None:
    async with _restarted(example_config_path, credential=credential) as pub:
        before = pub.target.read_bytes()
        await pub.tick()
        await pub.tick()
        assert pub.target.read_bytes() == before
        assert pub.status()["ok"] is False
        assert pub.ready is bool(credential)


@pytest.mark.parametrize(("said", "now"), [
    ('[dm]\npersons = ["miles"]\n', ""), ('unit = "friends"', 'unit = "family"'),
], ids=["a private chat withdrawn", "the server moved to another unit"])
async def test_a_list_the_settings_no_longer_say_is_not_kept(
    example_config_path: Path, said: str, now: str,
) -> None:
    async with _restarted(example_config_path) as pub:
        assert _read(pub)["dm_allowed_senders"]
        assert POLICY.count(said) == 1
        _write(example_config_path.parent / "policy.toml", POLICY.replace(said, now))
        await pub.tick()
        told = _read(pub)
        assert (told["rooms"], told["dm_allowed_senders"]) == ([], [])
        assert told["access_unknown"] == "server_unread"


@pytest.mark.parametrize("now", ['persons = []', 'persons = "*"', 'persons = ["ada"]'])
async def test_a_list_with_other_senders_than_the_server_admits_now_is_not_kept(
    example_config_path: Path, now: str,
) -> None:
    said = 'label = "The Server"\npersons = ["miles"]'
    async with _restarted(example_config_path) as pub:
        assert _read(pub)["room_receipt_senders"][ROOM]
        assert POLICY.count(said) == 1
        _write(example_config_path.parent / "policy.toml",
               POLICY.replace(said, f'label = "The Server"\n{now}'))
        await pub.tick()
        assert _read(pub)["access_unknown"] == "server_unread"
        assert _read(pub)["room_receipt_senders"] == {}


async def test_managed_grants_never_rest_on_an_earlier_list(example_config_path: Path) -> None:
    direct: list[str] = []

    async def read(*_asked: Any) -> AdmittedSenders:
        return AdmittedSenders(rooms={}, direct=tuple(direct))

    async with _restarted(
            example_config_path, config_loader=_managed, read_senders=read) as pub:
        direct.extend(_read(pub)["dm_allowed_senders"])  # nothing else differs
        await pub.tick()
        assert _read(pub)["access_unknown"] == "server_unread"


async def test_a_server_the_bridge_says_she_is_not_in_holds_nothing_back(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nora.platform.bridge.contract import NoSuchThingError
    from tests.unit import test_bridge_projection

    async def gone(*_asked: Any) -> None:
        raise NoSuchThingError("no such server")

    async with _restarted(example_config_path) as pub:
        monkeypatch.setattr(test_bridge_projection._Upstream, "rooms", gone)
        runner, base = await _bridge_server(dict(STATE))
        pub._ask_bridge(base)
        await pub.tick()
        assert "access_unknown" not in _read(pub)
        assert (_read(pub)["rooms"], pub.status()["directory"]["stale"]) == ([], True)
        await runner.cleanup()
