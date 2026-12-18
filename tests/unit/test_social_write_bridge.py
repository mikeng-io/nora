"""A5 confused-deputy, bridge isolation and durable halt tests for social writes."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from nora.domain.social_actions import MUTATIVE_CAPS, RateLimit, WriteCap, sign_action_token
from nora.infra.social.bridge_server import SocialBridge
from nora.infra.social.write_bridge import (
    DurableHaltStore,
    SocialWriteBridge,
    UpstreamWriteResult,
)

_AUTH = "bridge-test-auth-token"
_SECRET = b"bridge-test-hmac-secret-32-bytes"
_RECOVERY = "operator-recovery-token-xyz"
_NOW = 1_750_000_000


class _RecordingBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []
        self.next_result: UpstreamWriteResult = UpstreamWriteResult(ok=True)
        self.requests: list[dict[str, Any]] = [{"username": "alice.ig", "igid": "1001"}]

    async def perform(
        self,
        *,
        network: str,
        account: str,
        operation: str,
        canonical_target_id: str,
        idempotency_key: str | None = None,
    ) -> UpstreamWriteResult:
        self.calls.append((network, account, operation, canonical_target_id))
        return self.next_result

    async def verify_state(
        self, *, network: str, account: str, verb: str, canonical_target_id: str
    ) -> bool | None:
        return True

    async def list_requests(
        self, *, network: str, account: str, limit: int
    ) -> tuple[bool, list[dict[str, Any]], str]:
        return True, list(self.requests[:limit]), "ok"


def _signed_body(
    *,
    account: str = "primary",
    network: str = "instagram",
    verb: str = "like",
    target: str = "post:ABC123",
    occasion: str = "called",
    act_id: str = "act:1",
    expires_at: int = _NOW + 60,
    token_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tok = sign_action_token(
        secret=_SECRET,
        account=account,
        network=network,
        verb=verb,
        canonical_target_id=target,
        occasion=occasion,
        act_id=act_id,
        expires_at=expires_at,
    ).to_dict()
    if token_overrides:
        tok.update(token_overrides)
    return {
        "account": account,
        "network": network,
        "verb": verb,
        "canonical_target_id": target,
        "occasion": occasion,
        "act_id": act_id,
        "token": tok,
    }


@pytest.mark.asyncio
async def test_read_bridge_refuses_every_write_verb_without_spawning() -> None:
    """The existing read endpoint never accepts any mutative social verb."""
    spawned: list[list[str]] = []

    async def _runner(argv: list[str], _seconds: float) -> tuple[int | None, str, str]:
        spawned.append(argv)
        return 0, "{}", ""

    bridge = SocialBridge(runner=_runner)
    async with TestClient(TestServer(bridge.app())) as client:
        for cap in MUTATIVE_CAPS:
            for platform in ("instagram", "x", "linkedin"):
                resp = await client.post(
                    "/read",
                    json={"platform": platform, "what": cap.value, "target": "post:ABC123"},
                )
                assert resp.status == 400
    assert spawned == []


@pytest.mark.asyncio
async def test_write_bridge_refuses_unauthenticated_callers(tmp_path) -> None:
    backend = _RecordingBackend()
    bridge = SocialWriteBridge(
        auth_token=_AUTH,
        signing_secret=_SECRET,
        halt_store=DurableHaltStore(tmp_path / "halt.json"),
        backend=backend,
        clock=lambda: float(_NOW),
    )
    async with TestClient(TestServer(bridge.app())) as client:
        no_hdr = await client.post("/v1/actions", json=_signed_body())
        bad_hdr = await client.post(
            "/v1/actions",
            json=_signed_body(),
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert no_hdr.status == 401
        assert bad_hdr.status == 401
    assert backend.calls == []


@pytest.mark.asyncio
async def test_write_bridge_refuses_expired_replayed_tampered_and_mismatched_tokens(
    tmp_path,
) -> None:
    backend = _RecordingBackend()
    fast_limits = {
        cap.value: RateLimit(max_calls=50, window_seconds=3600.0) for cap in MUTATIVE_CAPS
    }
    bridge = SocialWriteBridge(
        auth_token=_AUTH,
        signing_secret=_SECRET,
        halt_store=DurableHaltStore(tmp_path / "halt.json"),
        backend=backend,
        rate_limits=fast_limits,
        clock=lambda: float(_NOW),
    )
    headers = {"Authorization": f"Bearer {_AUTH}"}
    async with TestClient(TestServer(bridge.app())) as client:
        # Expired token refused
        r_exp = await client.post(
            "/v1/actions", json=_signed_body(expires_at=_NOW - 5), headers=headers
        )
        assert r_exp.status == 403
        assert (await r_exp.json())["error"]["code"] == "expired"

        # Tampered signature refused
        r_sig = await client.post(
            "/v1/actions",
            json=_signed_body(token_overrides={"signature": "0" * 64}),
            headers=headers,
        )
        assert r_sig.status == 403
        assert (await r_sig.json())["error"]["code"] == "bad_signature"

        # Mismatched field (account, target, verb, act_id, occasion) refused
        for field_name, bad_val in (
            ("account", "other-account"),
            ("canonical_target_id", "post:OTHER999"),
            ("verb", "unlike"),
            ("act_id", "act:other"),
            ("occasion", "proactive"),
        ):
            body = _signed_body()
            body[field_name] = bad_val
            r_mis = await client.post("/v1/actions", json=body, headers=headers)
            assert r_mis.status == 403
            assert (await r_mis.json())["error"]["code"] == "binding_mismatch"

        # Valid token succeeds once, replay of same nonce refused
        valid = _signed_body()
        r_ok = await client.post("/v1/actions", json=valid, headers=headers)
        assert r_ok.status == 200
        r_rep = await client.post("/v1/actions", json=valid, headers=headers)
        assert r_rep.status == 403
        assert (await r_rep.json())["error"]["code"] == "replayed_nonce"
    assert len(backend.calls) == 1


@pytest.mark.asyncio
async def test_write_bridge_validates_allowlist_targets_and_rate_limits(tmp_path) -> None:
    backend = _RecordingBackend()
    tight_limits = {
        WriteCap.LIKE.value: RateLimit(max_calls=1, window_seconds=3600.0),
    }
    bridge = SocialWriteBridge(
        auth_token=_AUTH,
        signing_secret=_SECRET,
        halt_store=DurableHaltStore(tmp_path / "halt.json"),
        backend=backend,
        rate_limits=tight_limits,
        clock=lambda: float(_NOW),
    )
    headers = {"Authorization": f"Bearer {_AUTH}"}
    async with TestClient(TestServer(bridge.app())) as client:
        # Unlisted verb refused
        r_unlisted = await client.post(
            "/v1/actions", json=_signed_body(verb="comment"), headers=headers
        )
        assert r_unlisted.status == 403

        # Bad target shapes refused (raw URL, wrong prefix, traversal)
        for bad_target in (
            "https://www.instagram.com/p/ABC123/",
            "account:1001",
            "post:../escape",
        ):
            r_bad = await client.post(
                "/v1/actions", json=_signed_body(verb="like", target=bad_target), headers=headers
            )
            assert r_bad.status == 400

        # Rate limit allows 1 call and refuses 2nd with 429
        r1 = await client.post("/v1/actions", json=_signed_body(act_id="act:r1"), headers=headers)
        assert r1.status == 200
        r2 = await client.post("/v1/actions", json=_signed_body(act_id="act:r2"), headers=headers)
        assert r2.status == 429
    assert len(backend.calls) == 1


@pytest.mark.asyncio
async def test_checkpoint_or_429_persists_durable_halt_across_restart_until_recovery(
    tmp_path,
) -> None:
    halt_path = tmp_path / "durable_halt.json"
    backend1 = _RecordingBackend()
    backend1.next_result = UpstreamWriteResult(ok=False, code="http_429", http_status=429)
    bridge1 = SocialWriteBridge(
        auth_token=_AUTH,
        signing_secret=_SECRET,
        recovery_token=_RECOVERY,
        halt_store=DurableHaltStore(halt_path),
        backend=backend1,
        rate_limits={
            cap.value: RateLimit(max_calls=50, window_seconds=3600.0) for cap in MUTATIVE_CAPS
        },
        clock=lambda: float(_NOW),
    )
    headers = {"Authorization": f"Bearer {_AUTH}"}
    async with TestClient(TestServer(bridge1.app())) as client1:
        r_halt = await client1.post(
            "/v1/actions", json=_signed_body(act_id="act:trip"), headers=headers
        )
        assert r_halt.status == 503
        assert (await r_halt.json())["error"]["code"] == "account_halted"

    # Simulate full bridge process restart loading from the same disk path.
    backend2 = _RecordingBackend()
    bridge2 = SocialWriteBridge(
        auth_token=_AUTH,
        signing_secret=_SECRET,
        recovery_token=_RECOVERY,
        halt_store=DurableHaltStore(halt_path),
        backend=backend2,
        rate_limits={
            cap.value: RateLimit(max_calls=50, window_seconds=3600.0) for cap in MUTATIVE_CAPS
        },
        clock=lambda: float(_NOW + 10),
    )
    async with TestClient(TestServer(bridge2.app())) as client2:
        r_status = await client2.get("/v1/halt/primary", headers=headers)
        assert (await r_status.json())["halted"] is True

        # Every write verb and list_requests stay halted after restart.
        r_follow = await client2.post(
            "/v1/actions",
            json=_signed_body(
                verb="follow", target="account:1001", act_id="act:after-restart"
            ),
            headers=headers,
        )
        assert r_follow.status == 503
        r_req = await client2.get(
            "/v1/requests?network=instagram&account=primary", headers=headers
        )
        assert r_req.status == 503
        assert backend2.calls == []

        # Wrong recovery token refused; valid operator recovery clears durable halt.
        r_bad_rec = await client2.post(
            "/v1/halt/primary/recover", json={"recovery_token": "wrong"}, headers=headers
        )
        assert r_bad_rec.status == 403
        r_rec = await client2.post(
            "/v1/halt/primary/recover", json={"recovery_token": _RECOVERY}, headers=headers
        )
        assert r_rec.status == 200
        assert (await r_rec.json())["recovered"] is True

        r_ok = await client2.post(
            "/v1/actions",
            json=_signed_body(verb="like", target="post:AFTER1", act_id="act:recovered"),
            headers=headers,
        )
        assert r_ok.status == 200
        assert len(backend2.calls) == 1
