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
    """The clock is the host's own `TZ`, where it was one place's."""
    for name in ("nora", "presence", "analytics"):
        before, after = (services[name]["environment"] for services in (old, new))
        if before["TZ"] == "Asia/Hong_Kong":
            assert after["TZ"] == "UTC"  # what a host that sets none gets
            before["TZ"] = after["TZ"]
