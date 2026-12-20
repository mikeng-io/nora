"""Pin GET /health body and status, and verify the system health API read."""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nora.domain.ports import AdapterHealth, PlatformIdentity
from nora.obs.health import LLMState, build_health_app
from nora.obs.metrics import Metrics
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore


@dataclass
class _FixedDoctrine:
    sha256: str


class _FixedDoctrineStore:
    def __init__(self, sha256: str | None) -> None:
        self._sha256 = sha256

    def get(self) -> _FixedDoctrine:
        if self._sha256 is None:
            raise RuntimeError("doctrine unreadable")
        return _FixedDoctrine(sha256=self._sha256)


class _FixedAdapter:
    def __init__(
        self,
        platform: str,
        *,
        health: AdapterHealth | None,
        account: str | None = None,
    ) -> None:
        self.platform = platform
        self._health = health
        self._account = account

    async def health(self) -> AdapterHealth:
        if self._health is None:
            raise RuntimeError("adapter unreachable")
        return self._health

    async def resolve_identity(self) -> PlatformIdentity:
        if self._account is None:
            raise RuntimeError("identity unavailable")
        return PlatformIdentity(platform=self.platform, primary=self._account)


class _BrokenStore(FakeRecordStore):
    async def stats(self) -> dict[str, int]:
        raise RuntimeError("store unreachable")


async def test_health_endpoint_body_and_status_pinned_healthy(
    aiohttp_client: Any, tmp_path: Path,
) -> None:
    """Pin the complete GET /health payload and 200 status with fixed inputs and clock."""
    identity_file = tmp_path / "identity.toml"
    identity_file.write_text("# placeholder\n", encoding="utf-8")
    policy_file = tmp_path / "policy.toml"
    policy_file.write_text("# placeholder\n", encoding="utf-8")

    signal = _FixedAdapter(
        "signal",
        health=AdapterHealth(
            platform="signal",
            connected=True,
            last_event_age_seconds=12.5,
            degraded=False,
            detail="signal-live-detail",
        ),
        account="acct-signal-synth",
    )
    instagram = _FixedAdapter(
        "instagram",
        health=AdapterHealth(
            platform="instagram",
            connected=False,
            last_event_age_seconds=None,
            degraded=True,
            detail="session-challenged-detail",
        ),
        account=None,
    )
    registry = AdapterRegistry(
        adapters={"signal": signal, "instagram": instagram},
        identities={
            "signal": PlatformIdentity(platform="signal", primary="acct-signal-synth"),
        },
    )
    metrics = Metrics()
    metrics.inc("nora_errors_total", stage="test")
    llm_state = LLMState()
    llm_state.last_success_at = 1_700_000_050.0
    started_at = 1_700_000_000.0
    now = 1_700_000_120.5

    app = build_health_app(
        adapter=signal,
        adapters=registry.adapters,
        registry=registry,
        store=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore("a" * 64),
        metrics=metrics,
        started_at=started_at,
        llm_state=llm_state,
        identity_file=identity_file,
        policy_file=policy_file,
        config_reload=lambda: {"identity": {"last_reload": "ok"}},
        computer_health=lambda: {"state": "ok", "scopes": 1},
        clock=lambda: now,
    )
    client = await aiohttp_client(app)
    response = await client.get("/health")
    body = await response.json()

    assert response.status == 200
    assert body == {
        "sse": {
            "connected": True,
            "last_event_age_seconds": 12.5,
            "platform": "signal",
            "account": "acct-signal-synth",
        },
        "platforms": {
            "signal": {
                "connected": True,
                "last_event_age_seconds": 12.5,
                "degraded": False,
                "detail": "signal-live-detail",
                "account": "acct-signal-synth",
                "state": "live",
            },
            "instagram": {
                "connected": False,
                "last_event_age_seconds": None,
                "degraded": True,
                "detail": "session-challenged-detail",
                "account": None,
                "state": "degraded",
            },
        },
        "store": {"reachable": True, "rows": 0},
        "omniroute": {"last_success_at": 1_700_000_050.0},
        "errors_since_restart": 1.0,
        "uptime_seconds": 120.5,
        "doctrine_sha256": "a" * 64,
        "strands_version": importlib.metadata.version("strands-agents"),
        "computer": {"state": "ok", "scopes": 1},
        "config": {
            "identity": {
                "disk_mtime": body["config"]["identity"]["disk_mtime"],
                "stale": True,
                "last_reload": "ok",
            },
            "policy": {
                "disk_mtime": body["config"]["policy"]["disk_mtime"],
                "stale": True,
            },
        },
    }
    assert body["config"]["identity"]["disk_mtime"] is not None
    assert body["config"]["policy"]["disk_mtime"] is not None


async def test_health_endpoint_body_and_status_pinned_unhealthy(aiohttp_client: Any) -> None:
    """Pin the complete GET /health payload and 503 status when dependencies fail."""
    signal = _FixedAdapter("signal", health=None, account=None)
    discord = _FixedAdapter(
        "discord",
        health=AdapterHealth(
            platform="discord",
            connected=False,
            last_event_age_seconds=None,
            degraded=False,
            detail="gateway-down",
        ),
        account="acct-discord-synth",
    )
    metrics = Metrics()
    started_at = 1_700_000_000.0
    now = 1_700_000_042.0

    app = build_health_app(
        adapter=signal,
        adapters={"signal": signal, "discord": discord},
        store=_BrokenStore(),
        doctrine_store=_FixedDoctrineStore(None),
        metrics=metrics,
        started_at=started_at,
        llm_state=LLMState(),
        clock=lambda: now,
    )
    client = await aiohttp_client(app)
    response = await client.get("/health")
    body = await response.json()

    assert response.status == 503
    assert body == {
        "sse": {"connected": False},
        "platforms": {
            "signal": {
                "connected": False,
                "last_event_age_seconds": None,
                "account": None,
                "degraded": False,
                "detail": "",
            },
            "discord": {
                "connected": False,
                "last_event_age_seconds": None,
                "degraded": False,
                "detail": "gateway-down",
                "account": "acct-discord-synth",
            },
        },
        "store": {"reachable": False},
        "omniroute": {"last_success_at": None},
        "errors_since_restart": 0.0,
        "uptime_seconds": 42.0,
        "doctrine_sha256": None,
        "strands_version": importlib.metadata.version("strands-agents"),
    }
