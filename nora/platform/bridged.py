"""Which platforms the settings give to a bridge."""

from __future__ import annotations

from typing import Any


def is_bridge(cfg: Any) -> bool:
    return getattr(cfg, "mode", "direct") == "bridge"


def bridge_platforms(platforms: Any) -> list[str]:
    """Every enabled platform in `mode = "bridge"`, in the settings' order: what the
    composition's pre-registry bridge checks and the stream readers cover."""
    return [name for name, cfg in platforms if cfg.enabled and is_bridge(cfg)]
