"""Run the social bridge: on the accounts sandbox where `NORA_ACCOUNTS_SANDBOX_URL` names it, and
otherwise on the host's own OpenCLI. That one binds to loopback by default, because its /read has no
authentication and every reachable client can invoke the allowed reads; a container on a private
network also needs a reachable gateway address.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from aiohttp import web

from nora.domain.api import ContractName, ServiceRegistration
from nora.obs.logging import setup_logging
from nora.web.v1.services import Services

from .accounts_sandbox import AccountsSandbox
from .accounts_sessions import AccountSessions
from .bridge_server import SocialBridge


def parse_bind_hosts(raw: str) -> list[str]:
    """Split a comma-separated bind-host value; empty → the loopback default."""
    hosts = [h.strip() for h in raw.split(",") if h.strip()]
    return hosts or ["127.0.0.1"]


def build_bridge(env: Mapping[str, str]) -> SocialBridge:
    """Wire the bridge from its environment, or exit naming what is missing."""
    url = env.get("NORA_ACCOUNTS_SANDBOX_URL", "").strip()
    if not url:
        return SocialBridge(
            opencli_bin=env.get("OPENCLI_BIN", "opencli"),
            opencli_profile=env.get("OPENCLI_PROFILE", "nora"),
        )
    needed = ("NORA_SOCIAL_BRIDGE_RECOGNISER", "NORA_ACCOUNTS_SANDBOX_CREDENTIAL")
    recogniser, credential = values = [env.get(name, "").strip() for name in needed]
    if not all(values):
        missing = [name for name, value in zip(needed, values, strict=True) if not value]
        raise SystemExit(f"the social bridge needs {', '.join(missing)}")
    nora = ServiceRegistration(name="nora", contracts=frozenset({ContractName.SOURCES}))
    try:
        callers = Services([(nora, recogniser)])
    except ValueError as exc:
        raise SystemExit(f"NORA_SOCIAL_BRIDGE_RECOGNISER is not one: {exc}") from exc
    if callers.identify(f"Bearer {credential}") is not None:
        raise SystemExit("Nora and the social bridge need a credential each")
    sandbox = AccountsSandbox(url=url, credential=credential)
    state = Path(env.get("NORA_SOCIAL_BRIDGE_STATE_DIR", "/app/data"))
    return SocialBridge(
        callers=callers, sandbox=sandbox,
        sessions=AccountSessions(sandbox, state / "sessions.json"))


def main() -> None:
    setup_logging(service="social-bridge", level="INFO", format="json", secrets=[])
    port = int(os.environ.get("NORA_SOCIAL_BRIDGE_PORT", "19826"))
    hosts = parse_bind_hosts(os.environ.get("NORA_SOCIAL_BRIDGE_HOST", "127.0.0.1"))
    bridge = build_bridge(os.environ)
    # An access line would name whose page was read.
    web.run_app(bridge.app(), host=hosts, port=port, print=None, access_log=None)


if __name__ == "__main__":
    main()
