"""A release that still carries Keto, made from today's: the host's scripts take both."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_PARTS = Path(__file__).resolve().parents[1] / "fixtures" / "earlier_ory.yaml"
KETO_SECRETS = {"ORY_KETO_DB_PASSWORD": "generated-keto-db"}


def give_keto(model: dict[str, Any]) -> dict[str, Any]:
    """Put Keto's parts into a release's Compose model, in place."""
    ory = model["x-nora-ory"]
    for section, added in yaml.safe_load(_PARTS.read_text()).items():
        for name, part in added.items():
            ory.setdefault(section, {}).setdefault(name, {}).update(part)
    return model


def allow_telegram_and_the_hosts_clock(old: dict, new: dict) -> None:
    """Telegram's bridge is released and off, so Nora and the publisher have its values empty; and
    the clock is the host's own `TZ`, where it was one place's."""
    nora, publisher = (new[name]["environment"] for name in (
        "nora", "bridge-projection"))
    if "TELEGRAM_BRIDGE_CREDENTIAL" not in old["nora"]["environment"]:
        assert {nora.pop(name) for name in (
            "TELEGRAM_BRIDGE_CREDENTIAL", "TELEGRAM_BRIDGE_INTAKE_RECOGNISER",
            "NORA_SERVICE_TELEGRAM_BRIDGE")} == {""}
        assert publisher.pop("TELEGRAM_BRIDGE_PROJECTION_CREDENTIAL") == ""
        assert publisher.pop("TELEGRAM_BRIDGE_ACCOUNT_KEY") == "default"
        waits = new["nora"]["depends_on"].pop("telegram-bridge")
        assert waits == {"condition": "service_healthy", "required": False}
    for name in ("nora", "presence", "analytics"):
        before, after = (services[name]["environment"] for services in (old, new))
        if before["TZ"] == "Asia/Hong_Kong":
            assert after["TZ"] == "UTC"  # what a host that sets none gets
            before["TZ"] = after["TZ"]
