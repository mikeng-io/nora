"""Run the social write bridge: `python -m nora.infra.social.write_bridge_server`."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path

from aiohttp import web

from nora.infra.social.__main__ import parse_bind_hosts
from nora.infra.social.write_backend import InstagramSessionWriteBackend
from nora.infra.social.write_bridge import SocialWriteBridge
from nora.infra.social.write_state import DurableHaltStore, NonceLedger

#: All required: the bridge refuses to start without any one of them.
REQUIRED_ENV = (
    "NORA_SOCIAL_WRITE_TOKEN",
    "NORA_SOCIAL_ACTION_SECRET",
    "NORA_SOCIAL_RECOVERY_TOKEN",
    "NORA_SOCIAL_WRITE_STATE_DIR",
    "NORA_INSTAGRAM_BRIDGE_URL",
    "NORA_INSTAGRAM_WRITE_TOKEN",
)

#: "1" once instagram-bridge serves the `/social` routes. Anything else keeps every act
#: `unsupported` without sending it.
ROUTES_ENV = "NORA_INSTAGRAM_WRITE_ROUTES"


def build_bridge(env: Mapping[str, str]) -> SocialWriteBridge:
    """Wire the bridge from its environment, or exit naming what is missing."""
    values = {name: env.get(name, "").strip() for name in REQUIRED_ENV}
    if missing := [name for name, value in values.items() if not value]:
        raise SystemExit(f"social write bridge needs {', '.join(missing)}")
    secrets = [value for name, value in values.items() if name.endswith(("_TOKEN", "_SECRET"))]
    if len(set(secrets)) != len(secrets):
        raise SystemExit("social write bridge needs a different value for each token and secret")
    state_dir = Path(values["NORA_SOCIAL_WRITE_STATE_DIR"])
    return SocialWriteBridge(
        auth_token=values["NORA_SOCIAL_WRITE_TOKEN"],
        signing_secret=values["NORA_SOCIAL_ACTION_SECRET"].encode("utf-8"),
        recovery_token=values["NORA_SOCIAL_RECOVERY_TOKEN"],
        halt_store=DurableHaltStore(state_dir / "halts.json"),
        nonces=NonceLedger(state_dir / "nonces.sqlite3"),
        backend=InstagramSessionWriteBackend(
            base_url=values["NORA_INSTAGRAM_BRIDGE_URL"],
            auth_token=values["NORA_INSTAGRAM_WRITE_TOKEN"],
            routes_enabled=env.get(ROUTES_ENV, "").strip() == "1",
        ),
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    bridge = build_bridge(os.environ)
    web.run_app(
        bridge.app(),
        host=parse_bind_hosts(os.environ.get("NORA_SOCIAL_WRITE_BRIDGE_HOST", "127.0.0.1")),
        port=int(os.environ.get("NORA_SOCIAL_WRITE_BRIDGE_PORT", "19827")),
        print=None,
    )


if __name__ == "__main__":
    main()
