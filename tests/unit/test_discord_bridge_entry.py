"""What Discord's bridge makes of its environment before it opens anything: with whose token it
runs, and which settings stop it while it still waits for one."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from nora.config import ConfigError

ENTRY = Path(__file__).resolve().parents[2] / "deploy/discord-bridge/entry.py"
_ASKS = {"DISCORD_BOT_TOKEN": "", "NORA_BRIDGE_CONNECTION_URL": "http://nora:9110",
         "NORA_BRIDGE_CONNECTION_CREDENTIAL": "made-up"}
_ENV = {
    "NORA_BRIDGE_ACCOUNT_KEY": "dc-acct-1",
    "DISCORD_BOT_TOKEN": "GENERATED.fake.token",
    "NORA_BRIDGE_INTAKE_URL": "http://nora:9110",
    "NORA_BRIDGE_INTAKE_CREDENTIAL": "generated-intake-cred",
    "DATABASE_URL": "postgresql+asyncpg://nora:generated@db:5432/nora",
    "NORA_BRIDGE_JOURNAL": "/data/bridge/journal/discord.jsonl",
    "NORA_BRIDGE_CORRELATION_KEY": "00" * 32,
}


@pytest.fixture
def entry(monkeypatch: pytest.MonkeyPatch, example_config_path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("discord_entry_of_a_test", ENTRY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # its dataclass looks itself up here
    monkeypatch.setattr(sys, "argv", ["entry.py", "--config", str(example_config_path)])
    spec.loader.exec_module(module)
    return module


def test_the_entry_reads_its_environment_and_keeps_the_token_out_of_its_repr(
    entry: ModuleType,
) -> None:
    settings = entry.config_from_env(_ENV)
    assert (settings.account_key, settings.port, settings.api_base) == (
        "dc-acct-1", 18093, "https://discord.com/api/v10")
    assert settings.bot_token == "GENERATED.fake.token"  # noqa: S105 — made up
    assert "GENERATED" not in repr(settings) and "generated-intake" not in repr(settings)


@pytest.mark.parametrize(("env", "serves"), [
    ({}, "run"),
    ({"DISCORD_BOT_TOKEN": ""}, "_waiting"),
    (_ASKS, "serve_with_own"),
    ({**_ASKS, "NORA_BRIDGE_INTAKE_CREDENTIAL": "", "NORA_BRIDGE_ACCOUNT_KEY": ""},
     "serve_with_own"),
    ({**_ASKS, "DISCORD_BOT_TOKEN": "GENERATED.fake.token"}, "_with_the_hosts"),
])
def test_the_hosts_token_is_used_as_ever_and_else_nora_is_asked_where_she_can_be(
    entry: ModuleType, env: dict[str, str], serves: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    chosen: list[str] = []
    for name in ("run", "_waiting", "serve_with_own", "_with_the_hosts"):
        monkeypatch.setattr(entry, name, lambda *_a, _name=name, **_k: chosen.append(_name))
    entry.serving({**_ENV, **env})
    assert chosen == [serves]


@pytest.mark.parametrize(("change", "error", "message"), [
    ({"NORA_BRIDGE_ACCOUNT_KEY": ""}, SystemExit, "NORA_BRIDGE_ACCOUNT_KEY"),
    ({"NORA_BRIDGE_INTAKE_URL": ""}, SystemExit, "NORA_BRIDGE_INTAKE_URL"),
    ({"NORA_BRIDGE_RECOGNISER": "not-one"}, SystemExit, "recogniser"),
    ({"DATABASE_URL": None}, KeyError, "DATABASE_URL"),
    ({"NORA_BRIDGE_JOURNAL": None}, KeyError, "NORA_BRIDGE_JOURNAL"),
    ({"NORA_BRIDGE_CONNECTION_CREDENTIAL": ""}, SystemExit, "go together"),
])
def test_a_wrong_setting_stops_the_start_and_not_the_moment_a_token_comes(
    entry: ModuleType, change: dict[str, str | None], error: type[BaseException], message: str,
) -> None:
    env = {**_ENV, **_ASKS, **change}
    with pytest.raises(error, match=message):
        entry.serving({name: value for name, value in env.items() if value is not None})


def test_a_config_file_that_cannot_be_read_stops_the_start_too(
    entry: ModuleType, example_config_path: Path,
) -> None:
    example_config_path.write_text("[platforms")
    with pytest.raises(ConfigError, match="invalid TOML"):
        entry.serving({**_ENV, **_ASKS})


def test_what_the_bridge_is_known_by_is_hidden_from_its_log(
    entry: ModuleType, example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden: list[str] = []
    monkeypatch.setattr("nora.obs.logging.setup_logging", lambda **log: hidden.extend(
        log["secrets"]))
    monkeypatch.setenv("NORA_BRIDGE_CONNECTION_CREDENTIAL", "what-it-asks-with")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "GENERATED.fake.token")
    entry._bootstrap_obs(str(example_config_path))
    assert {"what-it-asks-with", "GENERATED.fake.token"} <= set(hidden)
    hidden.clear()
    entry._bootstrap_obs("/nowhere/config.toml")
    assert {"what-it-asks-with", "GENERATED.fake.token"} <= set(hidden)
