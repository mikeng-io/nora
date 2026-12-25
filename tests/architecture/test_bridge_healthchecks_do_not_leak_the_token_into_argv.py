"""Whatever a healthcheck says stands in a process's arguments, which anything in the container can
read. `/live` and `/ready` ask for no caller, so no healthcheck needs a credential at all."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
_SECRET = re.compile(r"Authorization|Bearer|\w*(?:TOKEN|CREDENTIAL|SECRET|PASSWORD)")


def test_no_healthcheck_carries_a_credential() -> None:
    checks = {
        f"{path.name}:{service}": str(body["healthcheck"]["test"])
        for path in (ROOT / "docker-compose.yml", *(ROOT / "deploy").glob("*/compose*.yaml"))
        for service, body in (yaml.safe_load(path.read_text()).get("services") or {}).items()
        if "test" in (body.get("healthcheck") or {})}
    assert {f"docker-compose.yml:{name}" for name in ("instagram-bridge", "voice-sidecar")} <= set(
        checks)
    assert {name: check for name, check in checks.items() if _SECRET.search(check)} == {}
