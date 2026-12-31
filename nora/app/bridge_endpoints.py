"""Where each platform's bridge answers and the credential it knows Nora by, as the settings name
them."""

from __future__ import annotations

from typing import Any

from nora.domain.api import ContractName
from nora.platform.bridge.calls import BridgeEndpoint, held_twice


def bridge_endpoint(cfg: Any, platform: str) -> BridgeEndpoint:
    """The endpoint of `[platforms.<platform>]`; its credential is empty where none is set."""
    section = getattr(cfg.platforms, platform)
    return BridgeEndpoint(section.base_url, cfg.credentials.get(section.credential_env, ""))


def unknown_to_bridges(cfg: Any, platforms: Any) -> list[str]:
    """The settings that name no credential, of the bridges of `platforms`."""
    return [getattr(cfg.platforms, name).credential_env for name in platforms
            if not bridge_endpoint(cfg, name).token]


def unknown_intake_bridges(cfg: Any, platforms: Any) -> list[str]:
    """The bridged platforms (excluding in-process Telegram webhook) that have neither an explicit
    `[api.services]` intake registration nor their `intake_recogniser_env` set."""
    registered = {
        reg.platform_account
        for reg, _ in cfg.service_registrations()
        if ContractName.INTAKE in reg.contracts and reg.platform_account
    }
    missing: list[str] = []
    for name in platforms:
        section = getattr(cfg.platforms, name)
        if name == "telegram" and getattr(section, "webhook", False):
            continue
        if f"{name}:{section.account_key}" not in registered:
            missing.append(section.intake_recogniser_env)
    return missing


def shared_by_bridges(cfg: Any) -> list[str]:
    """The settings that name one credential for more than one bridge or audio controller."""
    names = [section.credential_env for _, section in cfg.platforms]
    names.append(cfg.speech.tts.controller_credential_env)
    return held_twice((name, cfg.credentials.get(name, "")) for name in names)
