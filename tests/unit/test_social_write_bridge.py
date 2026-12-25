"""The write bridge: isolation, single-use tokens, spacing, halts and its session backend."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from nora.domain.social_actions import (
    ACTION_CODES,
    MUTATIVE_CAPS,
    ActionFailureKind,
    ActionOutcome,
    RateLimit,
    WriteCap,
    sign_action_token,
)
from nora.infra.social import write_state
from nora.infra.social.action_client import InstagramSocialActionAdapter
from nora.infra.social.bridge_server import SocialBridge
from nora.infra.social.write_backend import InstagramSessionWriteBackend
from nora.infra.social.write_bridge import (
    WRITE_ALLOWLIST,
    SocialWriteBridge,
    UpstreamStateRead,
    UpstreamWriteResult,
    WriteBackend,
)
from nora.infra.social.write_bridge_server import REQUIRED_ENV, build_bridge
from nora.infra.social.write_state import (
    ActionRateLimiter,
    DurableHaltStore,
    NonceLedger,
)

_AUTH = "bridge-test-auth-token"
_SECRET = b"bridge-test-hmac-secret-32-bytes"
_RECOVERY = "operator-recovery-token-xyz"
_HEADERS = {"Authorization": f"Bearer {_AUTH}"}
_NOW = 1_750_000_000
_WORDS = "Generated words."
_FAST = {cap.value: RateLimit(50, 3600.0) for cap in MUTATIVE_CAPS}
_TARGETS = {
    cap: "post:ABC123" if operation.startswith("media_") else "account:1001"
    for (_, cap), operation in WRITE_ALLOWLIST.items()
}


class _Clock:
    """Time that moves only when something sleeps on it, or a test says so."""

    def __init__(self) -> None:
        self.now = float(_NOW)
        self.slept: list[float] = []
        self.during_sleep: Callable[[], None] = lambda: None

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        await asyncio.sleep(0)
        self.now += seconds
        self.during_sleep()


class _Backend:
    """Performs only operations it was told to expect, on exactly those targets."""

    def __init__(self, *expected: tuple[str, str]) -> None:
        self.expected = set(expected or (("media_like", "post:ABC123"),))
        self.calls: list[tuple[str, str]] = []
        self.texts: list[str] = []
        self.at: list[float] = []
        self.result = UpstreamWriteResult(ok=True)
        self.rows: Any = [{"username": "alice.ig", "full_name": "Generated", "igid": "1001"}]
        self.state = UpstreamStateRead("unavailable", "unavailable")
        self.clock: Callable[[], float] = lambda: 0.0

    async def perform(
        self, *, network: str, account: str, operation: str, canonical_target_id: str,
        idempotency_key: str | None = None, text: str = "",
    ) -> UpstreamWriteResult:
        self.calls.append((operation, canonical_target_id))
        self.texts.append(text)
        self.at.append(self.clock())
        if (network, account) != ("instagram", "primary"):
            return UpstreamWriteResult(ok=False, code="invalid_account", http_status=400)
        if (operation, canonical_target_id) not in self.expected:
            return UpstreamWriteResult(ok=False, code="invalid_target", http_status=400)
        return self.result

    async def verify_state(
        self, *, network: str, account: str, verb: str, canonical_target_id: str
    ) -> UpstreamStateRead:
        return self.state

    async def list_requests(
        self, *, network: str, account: str, limit: int
    ) -> tuple[bool, list[dict[str, Any]], str]:
        return True, self.rows, "ok"


def _bridge(directory: Path, backend: WriteBackend, **overrides: Any) -> SocialWriteBridge:
    clock = overrides.pop("clock", _Clock())
    if isinstance(backend, _Backend):
        backend.clock = clock
    return SocialWriteBridge(**{
        "auth_token": _AUTH, "signing_secret": _SECRET, "recovery_token": _RECOVERY,
        "halt_store": DurableHaltStore(directory / "halts.json"),
        "nonces": NonceLedger(directory / "nonces.sqlite3"),
        "backend": backend, "rate_limits": _FAST, "clock": clock, "sleep": clock.sleep,
        **overrides,
    })


@asynccontextmanager
async def _client(bridge: SocialWriteBridge) -> AsyncIterator[TestClient]:
    async with TestClient(TestServer(bridge.app()), headers=_HEADERS) as client:
        yield client


def _body(
    verb: str = "like", target: str = "post:ABC123", act_id: str = "act:1", *,
    expires_at: int = _NOW + 60, **token: Any,
) -> dict[str, Any]:
    fields = {
        "account": "primary", "network": "instagram", "verb": verb,
        "canonical_target_id": target, "occasion": "called", "act_id": act_id,
    }
    text = _WORDS if verb == "comment" else ""
    signed = sign_action_token(secret=_SECRET, expires_at=expires_at, text=text, **fields)
    return {**fields, **({"text": text} if text else {}), "token": {**signed.to_dict(), **token}}


async def _act(client: TestClient, body: dict[str, Any]) -> tuple[int, str]:
    response = await client.post("/v1/actions", json=body)
    answer = await response.json()
    return response.status, answer.get("error", {}).get("code", answer["status"])


# ---- Isolation and tokens ----


async def test_read_bridge_refuses_every_write_verb_without_spawning() -> None:
    spawned: list[list[str]] = []

    async def _runner(argv: list[str], _seconds: float) -> tuple[int | None, str, str]:
        spawned.append(argv)
        return 0, "{}", ""

    async with TestClient(TestServer(SocialBridge(runner=_runner).app())) as client:
        for cap in MUTATIVE_CAPS:
            for platform in ("instagram", "x", "linkedin"):
                response = await client.post("/read", json={
                    "platform": platform, "what": cap.value, "target": "post:ABC123"})
                assert response.status == 400
    assert spawned == []


@pytest.mark.parametrize("header", ["", "Bearer wrong", "Bearer wr\u00f6ng", f"Basic {_AUTH}"])
async def test_every_route_but_health_refuses_an_unauthenticated_caller(
    tmp_path: Path, header: str,
) -> None:
    backend = _Backend()
    async with TestClient(TestServer(_bridge(tmp_path, backend).app())) as client:
        headers = {"Authorization": header}
        answers = [
            await client.post("/v1/actions", json=_body(), headers=headers),
            await client.get("/v1/requests", headers=headers),
            await client.get("/v1/state", headers=headers),
            await client.get("/v1/actions/act:1", headers=headers),
            await client.get("/v1/halt/primary", headers=headers),
            await client.post("/v1/halt/primary/recover", json={}, headers=headers),
        ]
        assert [answer.status for answer in answers] == [401] * 6
    assert backend.calls == []


async def test_each_verb_reaches_the_backend_as_its_own_operation(tmp_path: Path) -> None:
    expected = [(operation, _TARGETS[verb]) for (_, verb), operation in WRITE_ALLOWLIST.items()]
    assert len(expected) == len(MUTATIVE_CAPS)
    backend = _Backend(*expected)
    async with _client(_bridge(tmp_path, backend)) as client:
        for n, (_, verb) in enumerate(WRITE_ALLOWLIST):
            assert await _act(client, _body(verb, _TARGETS[verb], f"act:{n}")) == (200, "ok")
        # The positive answers mean something only if a wrong target does not get one.
        assert (await _act(client, _body("like", "post:WRONG1", "act:x")))[0] == 502
    assert backend.calls == [*expected, ("media_like", "post:WRONG1")]
    # Only the comment carries words, and they arrive as they were signed.
    assert {op: text for (op, _), text in zip(backend.calls, backend.texts, strict=True)} == {
        operation: _WORDS if operation == "media_comment" else ""
        for operation in WRITE_ALLOWLIST.values()}


async def test_a_comment_is_posted_only_in_the_exact_words_it_was_signed_with(
    tmp_path: Path,
) -> None:
    backend = _Backend(("media_comment", "post:ABC123"))
    comment = _body("comment")
    async with _client(_bridge(tmp_path, backend)) as client:
        assert await _act(client, {**comment, "text": "Other words."}) == (403, "bad_signature")
        for text in ("", "  ", "x" * 321, 7, None):
            assert await _act(client, {**comment, "text": text}) == (400, "invalid_text")
        assert await _act(client, {**_body(), "text": _WORDS}) == (400, "invalid_text")
        assert await _act(client, _body("comment", "story:64_1001")) == (400, "invalid_target")
        assert backend.calls == []
        assert await _act(client, comment) == (200, "ok")


async def test_a_token_is_bound_signed_and_unexpired(tmp_path: Path) -> None:
    backend = _Backend()
    async with _client(_bridge(tmp_path, backend)) as client:
        assert await _act(client, _body(expires_at=_NOW)) == (403, "expired")
        assert await _act(client, _body(signature="0" * 64)) == (403, "bad_signature")
        for field, value in (
            ("account", "other-account"), ("canonical_target_id", "post:OTHER999"),
            ("verb", "unlike"), ("act_id", "act:other"), ("occasion", "proactive"),
        ):
            assert await _act(client, {**_body(), field: value}) == (403, "binding_mismatch")
        for target in ("https://www.instagram.com/p/ABC123/", "account:1001", "post:../escape"):
            assert (await _act(client, _body(target=target)))[0] == 400
        for verb, target in (("save", "story:64_1001"), ("follow", "story:64_1001"),
                             ("like", "story:64"), ("like", "story:64_1001_5")):
            assert await _act(client, _body(verb, target)) == (400, "invalid_target")
        assert await _act(client, _body("repost")) == (403, "verb_not_allowed")
        assert backend.calls == []
        assert await _act(client, _body()) == (200, "ok")


# ---- Replay ----


async def test_a_spent_token_is_refused_after_a_restart(tmp_path: Path) -> None:
    body = _body()
    first, second = _Backend(), _Backend()
    async with _client(_bridge(tmp_path, first)) as client:
        assert await _act(client, body) == (200, "ok")
        assert await _act(client, body) == (403, "replayed_nonce")
    async with _client(_bridge(tmp_path, second)) as client:
        assert await _act(client, body) == (403, "replayed_nonce")
        assert await _act(client, _body()) == (200, "ok")
    assert (len(first.calls), len(second.calls)) == (1, 1)


async def test_an_act_is_refused_when_its_nonce_cannot_be_recorded(tmp_path: Path) -> None:
    (tmp_path / "broken").write_text("not a database, and long enough to be read as one" * 20)
    backend = _Backend()
    bridge = _bridge(tmp_path, backend, nonces=NonceLedger(tmp_path / "broken"))
    async with _client(bridge) as client:
        assert await _act(client, _body()) == (503, "nonce_store_unavailable")
    assert backend.calls == []


def test_the_ledger_prunes_expired_nonces_and_refuses_when_full(tmp_path: Path) -> None:
    path = tmp_path / "nonces.sqlite3"
    ledger = NonceLedger(path, max_entries=2)
    assert ledger.claim("a", expires_at=_NOW + 60, now_s=_NOW) == "claimed"
    assert ledger.claim("b", expires_at=_NOW + 60, now_s=_NOW) == "claimed"
    assert ledger.claim("c", expires_at=_NOW + 60, now_s=_NOW) == "unavailable"
    # Expired, but kept an hour longer in case the clock steps back.
    assert ledger.claim("c", expires_at=_NOW + 200, now_s=_NOW + 120) == "unavailable"
    later = _NOW + 60 + 3600
    assert ledger.claim("c", expires_at=later + 60, now_s=later) == "claimed"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT nonce FROM spent_nonce").fetchall() == [("c",)]


# ---- The checks after the wait for a turn ----


_SPACED = {cap.value: RateLimit(3, 3600.0, 5.0, 2.0) for cap in MUTATIVE_CAPS}


async def test_a_token_that_expires_during_the_wait_is_refused(tmp_path: Path) -> None:
    clock, backend = _Clock(), _Backend()
    async with _client(_bridge(tmp_path, backend, clock=clock, rate_limits=_SPACED)) as client:
        assert await _act(client, _body(act_id="act:1")) == (200, "ok")
        short = _body(act_id="act:2", expires_at=int(clock.now) + 3)
        assert await _act(client, short) == (403, "expired")
    assert len(clock.slept) == 2 and clock.slept[1] >= 5.0
    assert len(backend.calls) == 1


async def test_an_account_halted_during_the_wait_is_refused(tmp_path: Path) -> None:
    clock, backend = _Clock(), _Backend()
    halts = DurableHaltStore(tmp_path / "halts.json")
    bridge = _bridge(tmp_path, backend, clock=clock, rate_limits=_SPACED, halt_store=halts)
    async with _client(bridge) as client:
        assert await _act(client, _body(act_id="act:1")) == (200, "ok")
        clock.during_sleep = lambda: bridge._activate_halt("primary", "checkpoint")
        assert await _act(client, _body(act_id="act:2")) == (503, "account_halted")
    assert len(backend.calls) == 1


# ---- Durable halts ----


async def _halted(client: TestClient) -> bool:
    return (await (await client.get("/v1/halt/primary")).json())["halted"]


@pytest.mark.parametrize("result", [
    UpstreamWriteResult(ok=False, code="checkpoint", http_status=400),
    UpstreamWriteResult(ok=False, code="strange text", http_status=429),
    UpstreamWriteResult(ok=False, code="rate_limited", http_status=200),
])
async def test_platform_pushback_halts_the_account_across_restarts_until_recovery(
    tmp_path: Path, result: UpstreamWriteResult,
) -> None:
    first, second = _Backend(), _Backend(("media_like", "post:ABC123"))
    first.result = result
    async with _client(_bridge(tmp_path, first)) as client:
        assert await _act(client, _body()) == (503, "account_halted")
    async with _client(_bridge(tmp_path, second)) as client:
        assert await _halted(client)
        assert await _act(client, _body("follow", "account:1001")) == (503, "account_halted")
        requests = await client.get("/v1/requests?network=instagram&account=primary")
        assert requests.status == 503
        assert second.calls == []

        for token, status in (("wrong", 403), (_RECOVERY, 200)):
            recovered = await client.post(
                "/v1/halt/primary/recover", json={"recovery_token": token})
            assert recovered.status == status
        assert await _act(client, _body(act_id="act:after")) == (200, "ok")
    assert not DurableHaltStore(tmp_path / "halts.json").is_halted("primary")


@pytest.mark.parametrize("content", [
    "{not json", "[]", '"halted"', '{"primary": "checkpoint"}', '{"primary": {"reason": 1}}',
    '{"other": {"reason": "free text", "halted_at": "2026-06-01T00:00:00+00:00"}}',
    '{"other": {"reason": "checkpoint", "halted_at": "yesterday"}}', "", None,
])
async def test_an_unreadable_halt_file_denies_every_write_until_recovery(
    tmp_path: Path, content: str | None,
) -> None:
    path = tmp_path / "halts.json"
    path.mkdir() if content is None else path.write_text(content)
    backend = _Backend()
    async with _client(_bridge(tmp_path, backend)) as client:
        assert await _halted(client)
        assert await _act(client, _body()) == (503, "account_halted")
        assert backend.calls == []
        recovered = await client.post(
            "/v1/halt/primary/recover", json={"recovery_token": _RECOVERY})
        if content is None:
            # A path that cannot be replaced stays halted rather than forgotten.
            assert recovered.status == 503 and await _halted(client)
            return
        assert recovered.status == 200
        assert await _act(client, _body(act_id="act:after")) == (200, "ok")
    assert json.loads(path.read_text()) == {}
    (kept,) = tmp_path.glob("halts.json.unreadable-*")  # noqa: ASYNC240 - test directory
    assert kept.read_text() == content


_STATE = "/v1/state?network=instagram&account=primary&verb=follow" \
    "&canonical_target_id=account:1001"


@pytest.mark.parametrize("answer", [
    (429, None), (400, {"error": {"code": "checkpoint"}}), (403, {"error": {"code": "challenge"}}),
])
async def test_pushback_on_a_state_read_halts_the_account_across_restarts(
    tmp_path: Path, answer: tuple[int, Any],
) -> None:
    async with _session() as (upstream, backend):
        upstream.answer = answer
        async with _client(_bridge(tmp_path, backend)) as client:
            response = await client.get(_STATE)
            assert response.status == 503
            assert (await response.json())["error"]["code"] == "account_halted"
    writes = _Backend()
    async with _client(_bridge(tmp_path, writes)) as client:
        assert await _halted(client)
        assert await _act(client, _body()) == (503, "account_halted")
    assert writes.calls == []


async def test_a_state_that_cannot_be_read_is_an_error_and_not_a_halt(tmp_path: Path) -> None:
    backend = _Backend()
    async with _client(_bridge(tmp_path, backend)) as client:
        assert (await client.get(_STATE)).status == 503
        assert not await _halted(client)
        for state, present in (("present", True), ("absent", False)):
            backend.state = UpstreamStateRead(state)
            assert (await (await client.get(_STATE)).json())["present"] is present


async def test_a_halt_that_cannot_be_stored_denies_every_write_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole disk fails between the request to the platform and its 429."""
    class _DiskFails(_Backend):
        async def perform(self, **kwargs: Any) -> UpstreamWriteResult:
            for name in ("replace", "unlink", "fsync"):
                monkeypatch.setattr(os, name, _no_space)
            return UpstreamWriteResult(ok=False, code="http_429", http_status=429)

    def _no_space(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, "generated")

    async with _client(_bridge(tmp_path, _DiskFails())) as client:
        assert (await client.get("/v1/health")).status == 200
        assert await _act(client, _body()) == (503, "account_halted")
        other = await client.get("/v1/halt/another")
        assert (await other.json())["halted"] is True
        assert (await client.get("/v1/health")).status == 503
    monkeypatch.undo()
    assert not (tmp_path / "halts.json").exists()

    backend = _Backend()
    async with _client(_bridge(tmp_path, backend)) as client:
        assert await _halted(client)
        assert await _act(client, _body(act_id="act:2")) == (503, "account_halted")
        assert backend.calls == []
        recovered = await client.post(
            "/v1/halt/primary/recover", json={"recovery_token": _RECOVERY})
        assert recovered.status == 200
        assert await _act(client, _body(act_id="act:3")) == (200, "ok")
    assert not DurableHaltStore(tmp_path / "halts.json").latched


async def test_nothing_is_sent_when_a_halt_could_not_be_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _read_only(*_args: Any) -> None:
        raise OSError(errno.EROFS, "generated")

    backend = _Backend()
    async with _client(_bridge(tmp_path, backend)) as client:
        monkeypatch.setattr(write_state, "_write_durably", _read_only)
        assert await _act(client, _body()) == (503, "unavailable")
        assert backend.calls == []
        monkeypatch.undo()
        assert await _act(client, _body(act_id="act:2")) == (200, "ok")


def test_the_marker_outlives_a_call_that_never_ended(tmp_path: Path) -> None:
    path = tmp_path / "halts.json"
    store = DurableHaltStore(path)
    with store.outstanding():
        with store.outstanding():
            pass
        # One call has ended; the other still has no answer, as after a crash here.
        assert DurableHaltStore(path).is_halted("primary")
    assert not DurableHaltStore(path).is_halted("primary")


# ---- What became of an act ----


async def _progress(client: TestClient, act_id: str) -> str:
    return (await (await client.get(f"/v1/actions/{act_id}")).json())["progress"]


@pytest.mark.parametrize(("result", "progress"), [
    (UpstreamWriteResult(ok=True), "done"),
    (UpstreamWriteResult(ok=False, code="timeout", http_status=504), "uncertain"),
    (UpstreamWriteResult(ok=False, code="strange text", http_status=500), "uncertain"),
    (UpstreamWriteResult(ok=False, code="not_found", http_status=404), "not_done"),
    (UpstreamWriteResult(ok=False, code="checkpoint", http_status=400), "not_done"),
])
async def test_the_bridge_tells_what_became_of_an_act(
    tmp_path: Path, result: UpstreamWriteResult, progress: str,
) -> None:
    backend = _Backend()
    backend.result = result
    async with _client(_bridge(tmp_path, backend)) as client:
        assert await _progress(client, "act:1") == "unknown"
        await _act(client, _body())
        assert await _progress(client, "act:1") == progress


# ---- Codes ----


@pytest.mark.parametrize(("status", "code", "kind"), [
    (502, "timeout", ActionFailureKind.TIMEOUT),
    (502, "uncertain", ActionFailureKind.TIMEOUT),
    (500, "Traceback: user 1001 at generated/path", ActionFailureKind.TIMEOUT),
    (404, "not_found", ActionFailureKind.NOT_FOUND),
    (501, "unsupported", ActionFailureKind.UNSUPPORTED),
    (503, "unavailable", ActionFailureKind.UNAVAILABLE),
    (403, "refused", ActionFailureKind.REFUSED),
])
async def test_an_upstream_failure_reaches_the_caller_in_the_closed_vocabulary(
    tmp_path: Path, status: int, code: str, kind: ActionFailureKind, caplog: Any,
) -> None:
    backend = _Backend()
    backend.result = UpstreamWriteResult(ok=False, code=code, http_status=status)
    outcome = await _through_the_adapter(_bridge(tmp_path, backend))
    assert outcome.failure is kind
    assert outcome.detail in ACTION_CODES
    assert "1001" not in caplog.text


async def test_a_backend_that_raises_leaves_the_effect_unknown(tmp_path: Path) -> None:
    class _Raises(_Backend):
        async def perform(self, **kwargs: Any) -> UpstreamWriteResult:
            raise TimeoutError

    outcome = await _through_the_adapter(_bridge(tmp_path, _Raises()))
    assert outcome.failure is ActionFailureKind.TIMEOUT


async def _through_the_adapter(bridge: SocialWriteBridge) -> ActionOutcome:
    async with TestServer(bridge.app()) as server:
        adapter = InstagramSocialActionAdapter(
            base_url=str(server.make_url("")), auth_token=_AUTH)
        return await adapter.execute(
            verb=WriteCap.LIKE, canonical_target_id="post:ABC123",
            token=sign_action_token(
                secret=_SECRET, account="primary", network="instagram", verb="like",
                canonical_target_id="post:ABC123", occasion="called", act_id="act:1",
                expires_at=_NOW + 60,
            ),
        )


@pytest.mark.parametrize("rows", [
    None, {}, ["alice.ig"], [{"username": "alice.ig"}, {"username": 7}],
    [{"username": "alice.ig"}, {"username": "not a handle"}], [{}],
])
async def test_a_malformed_request_list_is_unavailable_never_empty(
    tmp_path: Path, rows: Any,
) -> None:
    backend = _Backend()
    backend.rows = rows
    async with TestServer(_bridge(tmp_path, backend).app()) as server:
        adapter = InstagramSocialActionAdapter(
            base_url=str(server.make_url("")), auth_token=_AUTH)
        answer = await adapter.list_requests()
        assert (answer.status, answer.detail) == ("unavailable", "bad_body")
        backend.rows = []
        assert (await adapter.list_requests()).status == "nothing_found"


async def test_listed_requests_carry_handles_only(tmp_path: Path) -> None:
    async with _client(_bridge(tmp_path, _Backend())) as client:
        response = await client.get("/v1/requests?network=instagram&account=primary")
        assert await response.json() == {"status": "ok", "items": [{"username": "alice.ig"}]}


# ---- The Instagram session backend ----


class _SessionBridge:
    """The instagram-bridge's write surface: its bearer, checked before any route as the Go
    `RequireTokens` does, and every `/social` route a bridge could serve."""

    def __init__(self, *, serves_social: bool = True) -> None:
        self.serves_social = serves_social
        self.seen: list[str] = []
        self.liked: list[str] = []
        self.answer: tuple[int, Any] | None = None
        self.state: dict[str, Any] = {"following": False, "requested": False}

    def app(self) -> web.Application:
        @web.middleware
        async def require_token(request: web.Request, handler: Any) -> web.StreamResponse:
            self.seen.append(request.path)
            if request.headers.get("Authorization") != "Bearer session-token":
                return web.Response(status=401, text="unauthorized\n")
            return await handler(request)

        app = web.Application(middlewares=[require_token])
        if self.serves_social:
            app.router.add_post("/social/actions", self.act)
            app.router.add_get("/social/state", self.read_state)
            app.router.add_get("/social/requests", self.requests)
        return app

    def _refusal(self, _request: web.Request) -> web.Response | None:
        if self.answer is not None:
            status, body = self.answer
            return web.Response(status=status, text=json.dumps(body) if body else "gone")
        return None

    async def act(self, request: web.Request) -> web.Response:
        if refusal := self._refusal(request):
            return refusal
        body = await request.json()
        if body["operation"] != "media_like" or body["account"] != "primary":
            return web.json_response({"error": {"code": "unsupported"}}, status=501)
        if body["canonical_target_id"] != "post:ABC123":
            return web.json_response({"error": {"code": "not_found"}}, status=404)
        self.liked.append(body["canonical_target_id"])
        return web.json_response({"ok": True})

    async def read_state(self, request: web.Request) -> web.Response:
        if refusal := self._refusal(request):
            return refusal
        if request.query.get("canonical_target_id") not in ("account:1001", "post:ABC123"):
            return web.json_response({"error": {"code": "not_found"}}, status=404)
        return web.json_response(self.state)

    async def requests(self, request: web.Request) -> web.Response:
        if refusal := self._refusal(request):
            return refusal
        return web.json_response({"items": [{"username": "alice.ig"}]})


@asynccontextmanager
async def _session(
    token: str = "session-token",  # noqa: S107 - generated
    *, serves_social: bool = True, **options: Any,
) -> AsyncIterator[tuple[_SessionBridge, InstagramSessionWriteBackend]]:
    upstream = _SessionBridge(serves_social=serves_social)
    async with TestServer(upstream.app()) as server:
        yield upstream, InstagramSessionWriteBackend(
            base_url=str(server.make_url("")), auth_token=token, timeout_seconds=5,
            **options)


async def _perform(
    backend: InstagramSessionWriteBackend, operation: str = "media_like",
    target: str = "post:ABC123",
) -> UpstreamWriteResult:
    return await backend.perform(
        network="instagram", account="primary", operation=operation, canonical_target_id=target)


async def test_the_session_backend_sends_the_operation_and_target() -> None:
    async with _session() as (upstream, backend):
        assert (await _perform(backend)).ok
        assert (await _perform(backend, target="post:OTHER1")).code == "not_found"
        assert (await _perform(backend, operation="media_save")).code == "unsupported"
    assert upstream.liked == ["post:ABC123"]


async def _every_call(backend: InstagramSessionWriteBackend) -> set[str]:
    """The code each of the three routes answers with."""
    where = {"network": "instagram", "account": "primary"}
    return {
        (await _perform(backend)).code,
        (await backend.verify_state(
            **where, verb="follow", canonical_target_id="account:1001")).code,
        (await backend.list_requests(**where, limit=5))[2],
    }


@pytest.mark.parametrize("serves_social", [True, False])
async def test_a_refused_bearer_is_not_a_missing_route(serves_social: bool) -> None:
    """The bridge authenticates first, so a wrong bearer says nothing about the route."""
    async with _session("wrong", serves_social=serves_social) as (upstream, backend):
        assert await _every_call(backend) == {"auth_failed"}
        assert len(upstream.seen) == 3 and upstream.liked == []
    async with _session(serves_social=False) as (_, backend):
        assert await _every_call(backend) == {"unsupported"}


async def test_a_refused_bearer_reaches_nora_as_its_own_code(tmp_path: Path) -> None:
    async with _session("wrong") as (_, backend):
        outcome = await _through_the_adapter(_bridge(tmp_path, backend))
    assert (outcome.failure, outcome.detail) == (ActionFailureKind.UNAVAILABLE, "auth_failed")


@pytest.mark.parametrize(("answer", "code"), [
    ((404, None), "unsupported"),
    ((403, {"error": {"code": "forbidden"}}), "auth_failed"),
    ((200, {"ok": "yes"}), "uncertain"),
    ((500, {"error": "boom"}), "uncertain"),
    ((502, {"error": {"code": "timeout"}}), "timeout"),
    ((504, None), "timeout"),
    ((503, {"error": {"code": "unavailable"}}), "unavailable"),
    ((503, None), "uncertain"),
    ((400, {"error": {"code": "checkpoint"}}), "checkpoint"),
    ((429, None), "http_429"),
    ((422, {"error": {"code": "free text"}}), "refused"),
])
async def test_the_session_backend_names_only_what_the_answer_proves(
    answer: tuple[int, Any], code: str,
) -> None:
    async with _session() as (upstream, backend):
        upstream.answer = answer
        result = await _perform(backend)
    assert (result.ok, result.code) == (False, code)


async def test_a_refused_connection_is_the_only_lost_call_known_not_to_have_run() -> None:
    async with _session() as (_, backend):
        pass
    assert (await _perform(backend)).code == "unavailable"

    async def hang(_request: web.Request) -> web.Response:
        await asyncio.sleep(30)
        raise AssertionError("the client waited")

    app = web.Application()
    app.router.add_post("/social/actions", hang)
    async with TestServer(app) as server:
        slow = InstagramSessionWriteBackend(
            base_url=str(server.make_url("")), auth_token=_AUTH, timeout_seconds=0.2)
        assert (await _perform(slow)).code == "timeout"


@pytest.mark.parametrize(("state", "do", "undo"), [
    ({"following": True, "requested": False}, "present", "absent"),
    ({"following": False, "requested": True}, "present", "absent"),
    ({"following": False, "requested": False}, "absent", "present"),
    ({"following": "no", "requested": False}, "unavailable", "unavailable"),
    ({"liked": True}, "present", "absent"),
    ({"liked": False}, "absent", "present"),
    ({"liked": None}, "unavailable", "unavailable"),
])
async def test_read_back_answers_whether_the_verbs_own_state_holds(
    state: dict[str, Any], do: str, undo: str,
) -> None:
    verbs, target = (
        (("like", "unlike", "follow"), "post:ABC123") if "liked" in state
        else (("follow", "unfollow", "like"), "account:1001"))
    async with _session() as (upstream, backend):
        upstream.state = state
        answers = [
            (await backend.verify_state(
                network="instagram", account="primary", verb=verb,
                canonical_target_id=target)).state
            for verb in (*verbs, "save")
        ]
    assert answers == [do, undo, "unavailable", "unavailable"]


# ---- The server ----


def test_the_server_refuses_to_start_without_every_value(tmp_path: Path) -> None:
    env = {name: f"generated-{name}" for name in REQUIRED_ENV}
    env["NORA_SOCIAL_WRITE_STATE_DIR"] = str(tmp_path)
    assert isinstance(build_bridge(env), SocialWriteBridge)
    for name in REQUIRED_ENV:
        with pytest.raises(SystemExit, match=name):
            build_bridge({**env, name: " "})
    shared = {**env, "NORA_SOCIAL_RECOVERY_TOKEN": env["NORA_SOCIAL_WRITE_TOKEN"]}
    with pytest.raises(SystemExit, match="different value"):
        build_bridge(shared)


async def test_the_server_acts_through_the_instagram_session(tmp_path: Path) -> None:
    upstream = _SessionBridge()
    async with TestServer(upstream.app()) as session:
        bridge = build_bridge({
            "NORA_SOCIAL_WRITE_TOKEN": _AUTH, "NORA_SOCIAL_ACTION_SECRET": _SECRET.decode(),
            "NORA_SOCIAL_RECOVERY_TOKEN": _RECOVERY,
            "NORA_SOCIAL_WRITE_STATE_DIR": str(tmp_path / "state"),
            "NORA_INSTAGRAM_BRIDGE_URL": str(session.make_url("")),
            "NORA_INSTAGRAM_WRITE_TOKEN": "session-token",
        })
        ledger = tmp_path / "state" / "nonces.sqlite3"
        bridge._limiter = ActionRateLimiter(_FAST, path=ledger)
        far = 4_000_000_000
        async with _client(bridge) as client:
            assert await _act(client, _body(expires_at=far)) == (200, "ok")
            assert await _act(client, _body("save", act_id="act:2", expires_at=far)) == (
                501, "unsupported")
    assert upstream.liked == ["post:ABC123"]
    assert ledger.exists()


@pytest.mark.parametrize(("http_status", "code", "halted"), [
    (429, "http_429", True), (401, "auth_failed", False), (403, "auth_failed", False),
])
async def test_unreadable_upstream_body_preserves_http_status_classification(
    tmp_path: Path, http_status: int, code: str, halted: bool,
) -> None:
    async def bad(_request: web.Request) -> web.Response:
        return web.Response(status=http_status, body=b"\xff\xfe", content_type="application/json")

    app = web.Application()
    app.router.add_route("*", "/social/{tail:.*}", bad)
    async with TestServer(app) as server:
        be = InstagramSessionWriteBackend(
            base_url=str(server.make_url("")), auth_token=_AUTH)
        assert (await _perform(be)).code == code
        kw = {"network": "instagram", "account": "primary"}
        st = await be.verify_state(**kw, verb="follow", canonical_target_id="account:1001")
        assert (st.state, st.code) == ("pushback" if halted else "unavailable", code)
        assert (await be.list_requests(**kw, limit=5)) == (False, [], code)
        d = tmp_path / f"s{http_status}"
        async with _client(_bridge(d, be)) as client:
            r = await client.get(_STATE, headers={"Authorization": f"Bearer {_AUTH}"})
            assert r.status == (503 if halted else 502)
        assert DurableHaltStore(d / "halts.json").is_halted("primary") is halted
