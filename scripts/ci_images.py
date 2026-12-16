"""Resolve CI's Docker Hub references against the pinned GHCR inventory."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "ghcr.io/mikeng-io/nora-ci/"
INVENTORY = ROOT / ".github/ci-images.txt"
PIN = re.compile(r"[a-z0-9][a-z0-9._/-]*:[a-zA-Z0-9_.-]+@sha256:[a-f0-9]{64}")


@cache
def inventory() -> dict[str, str]:
    images: dict[str, str] = {}
    for ref in INVENTORY.read_text(encoding="utf-8").splitlines():
        if not PIN.fullmatch(ref):
            raise ValueError(f"Invalid mirror pin: {ref}")
        tag, _ = ref.split("@")
        if tag in images:
            raise ValueError(f"Duplicate mirror tag: {tag}")
        images[tag] = ref
    if not images:
        raise ValueError("The mirror inventory is empty")
    return images


def pinned(image: str) -> str:
    tag, separator, _ = image.partition("@")
    ref = inventory().get(tag)
    if ref is None or (separator and image != ref):
        raise ValueError(
            f"Add the exact pin for {image} to .github/ci-images.txt, "
            "then dispatch Mirror CI images on the candidate branch."
        )
    return ref


def image_for_ci(image: str) -> str:
    """Preserve the local reference or require the CI mirror's exact pin."""
    prefix = os.environ.get("NORA_CI_IMAGE_PREFIX")
    return prefix + pinned(image) if prefix else image


def build_policy() -> dict:
    """Redirect release builds, including historical recipes, at the BuildKit resolver."""
    rules = []
    for tag, ref in inventory().items():
        source = ref if "/" in tag else f"library/{ref}"
        rules.append({
            "action": "CONVERT",
            "selector": {"identifier": f"docker-image://docker.io/{source}"},
            "updates": {"identifier": f"docker-image://{PREFIX}{ref}"},
        })
    rules.append({
        "action": "DENY",
        "selector": {"identifier": "docker-image://docker.io/*", "matchType": "WILDCARD"},
    })
    return {"rules": rules}


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["build-policy"]:
            print(json.dumps(build_policy()))
        case ["ref", image]:
            print(PREFIX + pinned(image))
        case ["pull", image]:
            subprocess.run(["docker", "pull", PREFIX + pinned(image)], check=True)  # noqa: S603,S607
        case _:
            raise SystemExit(
                "usage: python -m scripts.ci_images build-policy | ref IMAGE | pull IMAGE"
            )
