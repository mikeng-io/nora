"""Where each platform's bridge answers and the credential it knows Nora by, as the settings name
them."""

from __future__ import annotations

from typing import Any

from nora.platform.bridge.calls import BridgeEndpoint, held_twice


def bridge_endpoint(cfg: Any, platform: str) -> BridgeEndpoint:
    """The endpoint of `[platforms.<platform>]`; its credential is empty where none is set."""
    section = getattr(cfg.platforms, platform)
    return BridgeEndpoint(section.base_url, cfg.credentials.get(section.credential_env, ""))


def unknown_to_bridges(cfg: Any, platforms: Any) -> list[str]:
    """The settings that name no credential, of the bridges of `platforms`."""
    return [getattr(cfg.platforms, name).credential_env for name in platforms
            if not bridge_endpoint(cfg, name).token]


def shared_by_bridges(cfg: Any) -> list[str]:
    """The settings that name one credential for more than one bridge, or a bridge's as the bearer
    that several services share."""
    names = [section.credential_env for _, section in cfg.platforms] + [cfg.bridges.token_env]
    return held_twice({name: cfg.credentials.get(name, "") for name in names})
