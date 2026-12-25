"""A credential is good at one bridge only: each bridge is given what recognises its own callers,
under settings of its own that the secret delivery knows."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.secret_delivery import NATIVE_CREDENTIALS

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
