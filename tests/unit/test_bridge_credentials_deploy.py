"""A credential is good at one bridge only: each bridge is given what recognises its own callers,
under settings of its own that the secret delivery knows."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.secret_delivery import NATIVE_CREDENTIALS, projection

ROOT = Path(__file__).resolve().parents[2]
_SERVICES = {
    **yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"],
    "telegram-bridge": yaml.safe_load(
        (ROOT / "deploy/telegram-bridge/compose.yaml").read_text())["services"]["telegram-bridge"]}


@pytest.mark.parametrize("platform", ["signal", "discord", "telegram"])
@pytest.mark.parametrize("caller", ["", "PROJECTION_", "OPERATOR_"])
def test_a_bridge_recognises_each_caller_by_a_setting_of_its_own(platform, caller):
    settings = dict(line.split("=", 1)
                    for line in _SERVICES[f"{platform}-bridge"]["environment"])
    own = f"{platform.upper()}_BRIDGE_{caller}RECOGNISER"
    assert settings[f"NORA_BRIDGE_{caller}RECOGNISER"] == f"${{{own}:-}}"
    assert own in NATIVE_CREDENTIALS


@pytest.mark.parametrize(("mode", "named", "asks"), [
    ("bridge", {}, False), ("bridge", {"controller_credential_env": "ITS_NAME"}, False),
    ("direct", {}, True), ("direct", {"controller_credential_env": "ITS_NAME"}, True)])
def test_nora_has_the_audio_controllers_credential_only_where_she_asks_them(mode, named, asks):
    name = named.get("controller_credential_env", "VOICE_CONTROLLER_CREDENTIAL")
    config = {"platforms": {"discord": {"enabled": True, "mode": mode}}, "speech": {"tts": {
        "sidecars": [{"guild": "1", "endpoint": "http://voice-sidecar:4600"}], **named}}}

    given = projection(config, {name: "made-up"})["services"]

    assert (name in given["nora"]["environment"]) is asks
    assert not any(one.startswith("VOICE_") for one in _SERVICES["nora"]["environment"])
    assert "VOICE_CONTROLLER_CREDENTIAL=${VOICE_CONTROLLER_CREDENTIAL:-}" in (
        _SERVICES["discord-bridge"]["environment"])
    assert not named or given["discord-bridge"]["environment"] == {name: "made-up"}


def test_nora_starts_after_every_bridge_and_only_signal_can_hold_her_back():
    telegram = yaml.safe_load((ROOT / "deploy/telegram-bridge/compose.yaml").read_text())
    waits = _SERVICES["nora"]["depends_on"] | telegram["services"]["nora"]["depends_on"]
    bridges = {name for name in _SERVICES if name.endswith("-bridge")}
    assert bridges == {f"{p}-bridge" for p in (
        "signal", "discord", "whatsapp", "instagram", "telegram")}
    for bridge in bridges:
        assert waits[bridge]["condition"] == "service_healthy"
        assert waits[bridge].get("required", True) is (bridge == "signal-bridge")


@pytest.mark.parametrize("platform", ["WHATSAPP", "INSTAGRAM"])
def test_the_operator_setting_of_every_other_bridge_is_a_credential_too(platform):
    assert f"{platform}_BRIDGE_OPERATOR_RECOGNISER" in NATIVE_CREDENTIALS
