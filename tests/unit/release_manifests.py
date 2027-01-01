"""A release as they were before the role groups, one image for each service: v8.0.136 is the last.

Its shape is that of the `deployments` branch's own `release.json`; the digests are made up.
"""

from __future__ import annotations

import json
from typing import Any

from scripts import release_bundle

LEGACY_SERVICES = (
    "http-egress", "nora", "stt", "voice-sidecar", "voice-wake", "signal-bridge", "discord-bridge",
    "whatsapp-bridge", "instagram-bridge", "bridge-projection", "presence", "analytics")
LEGACY_ARTIFACTS = (
    *(name for name in LEGACY_SERVICES if name not in ("presence", "analytics")),
    "face-recogniser", "portal", "telegram-bridge")


def legacy_manifest(version: str = "v8.0.136", commit: str = "b" * 40, channel: str = "release",
                    *, artifacts: bool = True) -> dict[str, Any]:
    pins = {name: f"{release_bundle.REGISTRY}{name}@sha256:{number:064x}"
            for number, name in enumerate(LEGACY_ARTIFACTS, 1)}
    manifest: dict[str, Any] = {
        "version": version, "commit": commit, "channel": channel,
        "services": {name: pins.get(name, pins["nora"]) for name in LEGACY_SERVICES}}
    if artifacts:
        manifest["artifacts"] = {name: {
            "name": name, "image": image, "version": version, "commit": commit, "channel": channel,
            "inputs": {
                "context": "c" * 40, "dockerfile": "d" * 64, "publisher": "e" * 64,
                "workflow": "f" * 40, "platform": "linux/amd64", "reusable": name != "nora",
                "external": {} if name != "signal-bridge" else {
                    f"deploy/signal-cli/signal-cli-0.14.7.tar.gz{end}": "a" * 64
                    for end in ("", ".asc")}}} for name, image in pins.items()}
    return manifest


def as_before_the_groups(tree: dict[str, Any], core: str) -> tuple[dict[str, Any], dict[str, str]]:
    """A rendered release and its services, each on the image it had then. `core` is Nora's now."""
    services = legacy_manifest(artifacts=False)["services"]
    tree = json.loads(json.dumps(tree).replace(core, services["nora"]))
    for name, image in services.items():
        tree["services"][name]["image"] = image
    return tree, services
