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
