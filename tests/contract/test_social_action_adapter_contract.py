"""Shared contract suite for `SocialActionAdapter` (Fake + InstagramSocialActionAdapter)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, ClassVar, get_args

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestServer

from nora.domain.social_actions import (
    MUTATIVE_CAPS,
    TIER2_MUTATIVE_CAPS,
    ActGuarantee,
    ActionFailureKind,
    ActionOutcome,
    PendingFollowRequest,
    RateLimit,
    SocialActionAdapter,
    WriteCap,
    sign_action_token,
)
from nora.infra.social.action_client import InstagramSocialActionAdapter
from nora.infra.social.write_bridge import (
    WRITE_ALLOWLIST,
    DurableHaltStore,
    NonceLedger,
    SocialWriteBridge,
    UpstreamStateRead,
    UpstreamWriteResult,
)
from nora.memory.domain.acts import Guarantee
from nora.testing import FakeSocialActionAdapter

_SECRET = b"contract-test-signing-secret-32b"
_AUTH_TOKEN = "contract-test-bearer-token"  # noqa: S105 - test fixture token
_NOW = 1_750_000_000


class _PlatformBackend:
    """A write backend that holds platform state and refuses an operation or target it does
    not know, so a wrong verb or target cannot pass."""

    _PREFIX: ClassVar = {"media": "post:", "user": "account:", "request": "account:"}

    def __init__(self) -> None:
        self.performed: list[tuple[str, str]] = []
        self.said: dict[str, str] = {}
        self.checkpoint = False
        self.state_map: dict[tuple[str, str], bool | None] = {}
        self.requests: list[dict[str, Any]] = []

    async def perform(
        self, *, network: str, account: str, operation: str, canonical_target_id: str,
        idempotency_key: str | None = None, text: str = "",
    ) -> UpstreamWriteResult:
        if self.checkpoint:
            return UpstreamWriteResult(ok=False, code="checkpoint", http_status=400)
        prefix = self._PREFIX.get(operation.partition("_")[0])
        if operation not in WRITE_ALLOWLIST.values() or prefix is None:
            return UpstreamWriteResult(ok=False, code="unsupported", http_status=501)
        if (network, account) != ("instagram", "primary") \
                or not canonical_target_id.startswith(prefix):
            return UpstreamWriteResult(ok=False, code="invalid_target", http_status=400)
        self.performed.append((operation, canonical_target_id))
        if text:
            self.said[canonical_target_id] = text
        return UpstreamWriteResult(ok=True)

    async def verify_state(
        self, *, network: str, account: str, verb: str, canonical_target_id: str
    ) -> UpstreamStateRead:
        held = self.state_map.get((verb, canonical_target_id))
        return UpstreamStateRead(
            "unavailable" if held is None else "present" if held else "absent")

    async def list_requests(
        self, *, network: str, account: str, limit: int
    ) -> tuple[bool, list[dict[str, Any]], str]:
        return True, list(self.requests[:limit]), "ok"


@dataclass
class _Harness:
    adapter: SocialActionAdapter
    set_requests: Any
    set_state: Any
    trigger_halt: Any
    performed: Callable[[], list[tuple[str, str]]]
    said: Callable[[], dict[str, str]]


@pytest_asyncio.fixture(params=["fake", "http"])
async def harness(request: pytest.FixtureRequest, tmp_path) -> AsyncIterator[_Harness]:
    if request.param == "fake":
        fake = FakeSocialActionAdapter(
            network="instagram",
            account="primary",
            signing_secret=_SECRET,
            clock=lambda: float(_NOW),
        )

        def _set_requests(items: list[PendingFollowRequest]) -> None:
            fake.pending_requests = list(items)

        def _set_state(verb: WriteCap, target: str, val: bool | None) -> None:
            fake.state_map[(verb, target)] = val

        def _trigger_halt() -> None:
            fake.scripted_outcomes[(WriteCap.LIKE, "post:HALT1")] = ActionOutcome(
                ok=False, failure=ActionFailureKind.HALT, detail="checkpoint"
            )

        yield _Harness(fake, _set_requests, _set_state, _trigger_halt, lambda: [
            (WRITE_ALLOWLIST[("instagram", call[0].value)], call[1]) for call in fake.calls
        ], lambda: fake.said)
        return

    backend = _PlatformBackend()
    halt_store = DurableHaltStore(tmp_path / "halt.json")
    fast_limits = {
        cap.value: RateLimit(max_calls=100, window_seconds=3600.0) for cap in MUTATIVE_CAPS
    }
    bridge = SocialWriteBridge(
        auth_token=_AUTH_TOKEN,
        signing_secret=_SECRET,
        halt_store=halt_store,
        nonces=NonceLedger(tmp_path / "nonces.sqlite3"),
        backend=backend,
        rate_limits=fast_limits,
        clock=lambda: float(_NOW),
    )
    server = TestServer(bridge.app())
    await server.start_server()
    try:
        adapter = InstagramSocialActionAdapter(
            base_url=str(server.make_url("")).rstrip("/"),
            auth_token=_AUTH_TOKEN,
            account="primary",
        )

        def _set_requests(items: list[PendingFollowRequest]) -> None:
            backend.requests = [
                {"username": r.username, "full_name": "Generated", "igid": "999999"}
                for r in items
            ]

        def _set_state(verb: WriteCap, target: str, val: bool | None) -> None:
            backend.state_map[(verb.value, target)] = val

        def _trigger_halt() -> None:
            backend.checkpoint = True

        yield _Harness(
            adapter, _set_requests, _set_state, _trigger_halt, lambda: list(backend.performed),
            lambda: backend.said)
    finally:
        await server.close()


def test_guarantee_vocabulary_matches_cognitive_graph() -> None:
    assert get_args(ActGuarantee) == get_args(Guarantee)


@pytest.mark.asyncio
async def test_adapter_declares_caps_honest_guarantees_and_rate_limits(harness: _Harness) -> None:
    adapter = harness.adapter
    assert isinstance(adapter, SocialActionAdapter)
    assert adapter.write_caps >= MUTATIVE_CAPS
    for cap in MUTATIVE_CAPS:
        assert adapter.guarantees[cap] in get_args(ActGuarantee)
        assert adapter.guarantees[cap] != "idempotent_effect"
        assert cap in adapter.rate_limits


@pytest.mark.asyncio
async def test_valid_signed_token_executes_and_replay_is_refused(harness: _Harness) -> None:
    token = sign_action_token(
        secret=_SECRET,
        account="primary",
        network="instagram",
        verb=WriteCap.LIKE.value,
        canonical_target_id="post:ABC123",
        occasion="called",
        act_id="act:1",
        expires_at=_NOW + 60,
    )
    first = await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:ABC123", token=token
    )
    assert first.ok is True
    replay = await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:ABC123", token=token
    )
    assert replay.ok is False
    assert replay.failure is ActionFailureKind.REFUSED


@pytest.mark.asyncio
async def test_each_verb_performs_its_own_operation_on_its_own_target(harness: _Harness) -> None:
    expected = []
    for n, verb in enumerate(sorted(MUTATIVE_CAPS)):
        target = f"account:{1000 + n}" if verb in TIER2_MUTATIVE_CAPS else f"post:CODE{n}"
        text = "Generated words." if verb is WriteCap.COMMENT else ""
        outcome = await harness.adapter.execute(
            verb=verb, canonical_target_id=target, words=text,
            token=sign_action_token(
                secret=_SECRET, account="primary", network="instagram", verb=verb.value,
                canonical_target_id=target, occasion="called", act_id=f"act:{n}",
                expires_at=_NOW + 60, text=text,
            ),
        )
        assert outcome.ok, verb
        expected.append((WRITE_ALLOWLIST[("instagram", verb.value)], target))
    assert harness.performed() == expected
    assert list(harness.said().values()) == ["Generated words."]


@pytest.mark.asyncio
async def test_expired_and_mismatched_tokens_are_refused(harness: _Harness) -> None:
    expired = sign_action_token(
        secret=_SECRET,
        account="primary",
        network="instagram",
        verb=WriteCap.LIKE.value,
        canonical_target_id="post:EXP1",
        occasion="called",
        act_id="act:exp",
        expires_at=_NOW - 1,
    )
    res_exp = await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:EXP1", token=expired
    )
    assert res_exp.ok is False
    assert res_exp.failure is ActionFailureKind.REFUSED

    mismatched = sign_action_token(
        secret=_SECRET,
        account="primary",
        network="instagram",
        verb=WriteCap.LIKE.value,
        canonical_target_id="post:ORIG1",
        occasion="called",
        act_id="act:mis",
        expires_at=_NOW + 60,
    )
    res_mis = await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:OTHER2", token=mismatched
    )
    assert res_mis.ok is False
    assert res_mis.failure is ActionFailureKind.REFUSED


@pytest.mark.asyncio
async def test_list_requests_returns_sanitized_handles_and_nothing_found(harness: _Harness) -> None:
    empty = await harness.adapter.list_requests(limit=10)
    assert empty.status == "nothing_found"
    harness.set_requests([PendingFollowRequest(username="alice.ig")])
    found = await harness.adapter.list_requests(limit=10)
    assert found.status == "ok"
    assert found.requests == (PendingFollowRequest(username="alice.ig"),)


@pytest.mark.asyncio
async def test_verify_state_honors_read_back_declaration(harness: _Harness) -> None:
    harness.set_state(WriteCap.FOLLOW, "account:1001", True)
    assert await harness.adapter.verify_state(
        verb=WriteCap.FOLLOW, canonical_target_id="account:1001"
    ) is True
    harness.set_state(WriteCap.FOLLOW, "account:1002", False)
    assert await harness.adapter.verify_state(
        verb=WriteCap.FOLLOW, canonical_target_id="account:1002"
    ) is False
    assert await harness.adapter.verify_state(
        verb=WriteCap.FOLLOW, canonical_target_id="account:1003"
    ) is None
    assert await harness.adapter.verify_state(
        verb=WriteCap.LIKE, canonical_target_id="post:ABC123"
    ) is None


@pytest.mark.asyncio
async def test_progress_names_only_an_act_the_bridge_took(harness: _Harness) -> None:
    def token(act_id: str, target: str) -> Any:
        return sign_action_token(
            secret=_SECRET, account="primary", network="instagram", verb="like",
            canonical_target_id=target, occasion="called", act_id=act_id, expires_at=_NOW + 60)

    assert await harness.adapter.act_progress(act_id="act:1") == "unknown"
    await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:ABC123", token=token("act:1", "post:ABC123"))
    assert await harness.adapter.act_progress(act_id="act:1") == "done"
    # Refused before it was taken: nothing is known about this one.
    await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:OTHER", token=token("act:2", "post:ABC123"))
    assert await harness.adapter.act_progress(act_id="act:2") == "unknown"
    harness.trigger_halt()
    await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:HALT1", token=token("act:3", "post:HALT1"))
    assert await harness.adapter.act_progress(act_id="act:3") == "not_done"


@pytest.mark.asyncio
async def test_checkpoint_activates_account_wide_halt(harness: _Harness) -> None:
    assert await harness.adapter.halt_state() == "clear"
    harness.trigger_halt()
    tok1 = sign_action_token(
        secret=_SECRET,
        account="primary",
        network="instagram",
        verb=WriteCap.LIKE.value,
        canonical_target_id="post:HALT1",
        occasion="called",
        act_id="act:halt1",
        expires_at=_NOW + 60,
    )
    res1 = await harness.adapter.execute(
        verb=WriteCap.LIKE, canonical_target_id="post:HALT1", token=tok1
    )
    assert res1.ok is False
    assert res1.failure is ActionFailureKind.HALT
    assert await harness.adapter.halt_state() == "halted"
    req_after = await harness.adapter.list_requests()
    assert req_after.status == "unavailable"
