"""Bind the host bridge to loopback by default because /read has no authentication and every
reachable client can invoke the allowed reads. A container on a private network also needs a
reachable gateway address.
"""

from __future__ import annotations

import os

from aiohttp import web

from nora.obs.logging import setup_logging

from .bridge_server import SocialBridge


def parse_bind_hosts(raw: str) -> list[str]:
    """Split a comma-separated bind-host value; empty → the loopback default."""
    hosts = [h.strip() for h in raw.split(",") if h.strip()]
    return hosts or ["127.0.0.1"]


def main() -> None:
    setup_logging(service="social-bridge", level="INFO", format="json", secrets=[])
    port = int(os.environ.get("NORA_SOCIAL_BRIDGE_PORT", "19826"))
    hosts = parse_bind_hosts(os.environ.get("NORA_SOCIAL_BRIDGE_HOST", "127.0.0.1"))
    bridge = SocialBridge(
        opencli_bin=os.environ.get("OPENCLI_BIN", "opencli"),
        opencli_profile=os.environ.get("OPENCLI_PROFILE", "nora"),
    )
    # An access line would name whose page was read.
    web.run_app(bridge.app(), host=hosts, port=port, print=None, access_log=None)


if __name__ == "__main__":
    main()
