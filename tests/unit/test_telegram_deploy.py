"""Telegram is off by default, and an installation without it starts exactly as before.

Also the bridge entry's environment contract: the bot token is required, an
unset account leg is refused, and every secret reaches the log redactor."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

from nora.config import load
from nora.obs.metrics import Metrics
from nora.platform.bridged import bridge_platforms
from nora.platform.registry import AdapterRegistry

ROOT = Path(__file__).resolve().parents[2]


def _without_telegram(path: Path) -> Path:
    """The example config as an installation from before Telegram existed writes it."""
    text = path.read_text()
    start = text.index("[platforms.telegram]")
    end = text.index("\n[", start + 1)
    path.write_text(text[:start] + text[end + 1:])
    return path


def test_a_config_with_no_telegram_settings_is_accepted_and_telegram_is_off(
        example_config_path):
    cfg = load(_without_telegram(example_config_path), require_secrets=False)
    assert "[platforms.telegram]" not in example_config_path.read_text()
    assert cfg.platforms.telegram.enabled is False
    assert "telegram" not in bridge_platforms(cfg.platforms)


async def test_a_disabled_telegram_builds_nothing_and_needs_no_bridge(example_config_path):
    cfg = load(_without_telegram(example_config_path), require_secrets=False)
    platforms = cfg.platforms.model_copy(update={
        "signal": cfg.platforms.signal.model_copy(update={"enabled": False})})
    registry = await AdapterRegistry.from_config(platforms, metrics=Metrics())
    assert registry.state_of("telegram") == "disabled"
    assert "telegram" not in registry.adapters


def test_the_default_compose_stack_has_no_telegram_service_or_variable():
    compose_text = (ROOT / "docker-compose.yml").read_text()
    compose = yaml.safe_load(compose_text)
    assert "telegram-bridge" not in compose["services"]
    assert not re.search(r"TELEGRAM_(BOT_TOKEN|BRIDGE)", compose_text)


def test_the_overlay_runs_one_unpublished_bridge_on_the_private_network():
    overlay = yaml.safe_load((ROOT / "deploy/telegram-bridge/compose.yaml").read_text())
    bridge = overlay["services"]["telegram-bridge"]
    assert "ports" not in bridge and bridge["networks"] == ["nora"]
    env = dict(e.split("=", 1) for e in bridge["environment"])
    # Neither is demanded: without a token the bridge waits, and with one it demands the leg.
    assert env["NORA_BRIDGE_ACCOUNT_KEY"] == "${TELEGRAM_BRIDGE_ACCOUNT_KEY:-}"
    assert env["TELEGRAM_BOT_TOKEN"] == "${TELEGRAM_BOT_TOKEN:-}"  # noqa: S105 — no secret
    projection = dict(e.split("=", 1) for e in overlay["services"]["bridge-projection"]
                      ["environment"])
    assert projection["TELEGRAM_BRIDGE_ACCOUNT_KEY"] == "${TELEGRAM_BRIDGE_ACCOUNT_KEY:-default}"
    assert overlay["services"]["nora"]["environment"] == [
        "TELEGRAM_BRIDGE_CREDENTIAL=${TELEGRAM_BRIDGE_CREDENTIAL:-}",
        "TELEGRAM_BRIDGE_INTAKE_RECOGNISER=${TELEGRAM_BRIDGE_INTAKE_RECOGNISER:-}",
        "NORA_SERVICE_TELEGRAM_BRIDGE=${NORA_SERVICE_TELEGRAM_BRIDGE:-}"]


def _entry():
    spec = importlib.util.spec_from_file_location(
        "telegram_bridge_entry", ROOT / "deploy/telegram-bridge/entry.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ENV = {
    "NORA_BRIDGE_ACCOUNT_KEY": "tg-acct-1",
    "TELEGRAM_BOT_TOKEN": "7000000001:GENERATEDfakeTokenValue_0123456789abc",
    "NORA_BRIDGE_INTAKE_URL": "http://nora:9110",
    "NORA_BRIDGE_INTAKE_CREDENTIAL": "generated-intake-cred",
    "DATABASE_URL": "postgresql+asyncpg://nora:generated@db:5432/nora",
    "NORA_BRIDGE_JOURNAL": "/data/bridge/journal/telegram.jsonl",
    "NORA_BRIDGE_CORRELATION_KEY": "00" * 32,
}


def test_the_entry_reads_its_environment_and_keeps_the_token_out_of_its_repr():
    cfg = _entry().config_from_env({**_ENV, "TELEGRAM_API_BASE": "http://elsewhere.invalid"})
    assert cfg.api_base == "https://api.telegram.org", "no setting can send the token elsewhere"
    assert (cfg.account_key, cfg.port) == ("tg-acct-1", 18094)
    assert cfg.intake is not None and cfg.intake.url == "http://nora:9110"
    assert "GENERATEDfake" not in repr(cfg)


@pytest.mark.parametrize(("change", "message"), [
    ({"TELEGRAM_BOT_TOKEN": ""}, "TELEGRAM_BOT_TOKEN"),
    ({"NORA_BRIDGE_ACCOUNT_KEY": "default"}, "NORA_BRIDGE_ACCOUNT_KEY"),
    ({"NORA_BRIDGE_RECOGNISER": "not-one"}, "recogniser"),
])
def test_the_entry_refuses_to_start_without_its_credentials(change, message):
    with pytest.raises(SystemExit, match=message):
        _entry().config_from_env({**_ENV, **change})


@pytest.mark.parametrize(("env", "serves"), [
    ({}, "run"),
    ({"TELEGRAM_BOT_TOKEN": ""}, "_waiting"),
    ({"TELEGRAM_BOT_TOKEN": "", "NORA_BRIDGE_CONNECTION_URL": "http://nora:9110",
      "NORA_BRIDGE_CONNECTION_CREDENTIAL": "made-up"}, "serve_with_own"),
    ({"TELEGRAM_BOT_TOKEN": "", "NORA_BRIDGE_INTAKE_CREDENTIAL": "",
      "NORA_BRIDGE_CONNECTION_URL": "http://nora:9110",
      "NORA_BRIDGE_CONNECTION_CREDENTIAL": "made-up"}, "serve_with_own"),
    ({"NORA_BRIDGE_CONNECTION_URL": "http://nora:9110",
      "NORA_BRIDGE_CONNECTION_CREDENTIAL": "made-up"}, "_with_the_hosts"),
])
def test_the_hosts_token_is_used_as_ever_and_else_nora_is_asked_where_she_can_be(
        env, serves, monkeypatch):
    entry, chosen = _entry(), []
    for name in ("run", "_waiting", "serve_with_own", "_with_the_hosts"):
        monkeypatch.setattr(entry, name, lambda *_a, _name=name, **_k: chosen.append(_name))
    entry.serving({**_ENV, **env})
    assert chosen == [serves]


def test_half_of_what_asking_nora_takes_stops_the_start():
    with pytest.raises(SystemExit, match="go together"):
        _entry().serving({**_ENV, "NORA_BRIDGE_CONNECTION_URL": "http://nora:9110"})
