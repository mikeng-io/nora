"""The released Kratos signs people in as Nora needs it: with the settings the development Kratos
has, which her sign-in is tested against, and the portal's own origin for passkeys."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import komodo_deploy

ROOT = Path(__file__).resolve().parents[2]
#: Where each Kratos says it is itself. No step of Nora's sends a browser there.
OWN_ADDRESSES = ("http://127.0.0.1:4455/recovery", "http://kratos:4433/recovery")


def _sign_in(config: dict[str, Any]) -> dict[str, Any]:
    """The settings sign-in rests on, without the addresses a Kratos gives of itself."""
    asked = config["selfservice"]
    assert asked["flows"]["recovery"].pop("ui_url") in OWN_ADDRESSES
    return {"session": config["session"], "feature_flags": config["feature_flags"],
            "methods": asked["methods"], "flows": asked["flows"]}


def _released() -> dict[str, Any]:
    ory = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["x-nora-ory"]
    return _sign_in(yaml.safe_load(ory["configs"]["ory-kratos"]["content"]))


def _with(settings: dict[str, str], config: dict[str, Any]) -> dict[str, Any]:
    """`config` as Kratos reads it beside these variables, for the passkey ones."""
    passkey: dict[str, Any] = {}
    names = {"ENABLED": ("enabled",), "CONFIG_RP_ID": ("config", "rp", "id"),
             "CONFIG_RP_DISPLAY_NAME": ("config", "rp", "display_name"),
             "CONFIG_RP_ORIGINS": ("config", "rp", "origins")}
    for variable, value in settings.items():
        *path, last = names[variable.removeprefix("SELFSERVICE_METHODS_PASSKEY_")]
        place = passkey
        for step in path:
            place = place.setdefault(step, {})
        place[last] = value if last in ("id", "display_name") else yaml.safe_load(value)
    return {**config, "methods": {**config["methods"], "passkey": passkey}}


def test_the_released_kratos_signs_people_in_as_the_tested_one_does():
    tested = _sign_in(yaml.safe_load((ROOT / "deploy/ory/kratos/kratos.dev.yaml").read_text()))
    [origin] = tested["methods"]["passkey"]["config"]["rp"]["origins"]
    released = _released()
    assert "passkey" not in released["methods"]  # a passkey needs a portal to belong to
    assert _with(komodo_deploy.passkey_settings(origin), released) == tested


@pytest.mark.parametrize(("origin", "host"), [
    ("https://portal.example", "portal.example"),
    ("https://portal.example:8443", "portal.example"),
    ("http://localhost:3401", "localhost"),
])
def test_a_passkey_belongs_to_the_portals_host_and_exact_origin(origin: str, host: str):
    passkey = _with(komodo_deploy.passkey_settings(origin), _released())["methods"]["passkey"]
    assert passkey["enabled"] is True
    assert (passkey["config"]["rp"]["id"], passkey["config"]["rp"]["origins"]) == (host, [origin])
