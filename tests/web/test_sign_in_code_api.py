"""Web tests for Nora's v1 sign-in code steps, browser cookie, Origin check and contract doc."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import (
    build_private_door,
    build_public_door,
    private_routes,
    public_routes,
)
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import SessionBinding
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationRecord,
    Outcome,
    PersonLifecycle,
    unavailable,
)
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import (
    AccountSessions,
    CodeSignIn,
)
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeIdentityRegistry
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.session_opener import FakeSessionOpener
from nora.testing.sign_in_codes import (
    CODE_PLATFORMS,
    FakeSignInCodes,
    every_platform_well,
)

PORTAL_ORIGIN = "https://portal.example"
OP_TOKEN = "synthetic-operator-token-sign-in-001"  # noqa: S105 — synthetic test fixture
PHONE = Identifier("signal", "phone", "+15550101111")
ACCOUNT_ID = "acct-person-a"


@dataclass
class _FixedDoctrine:
    sha256: str = "a" * 64


class _FixedDoctrineStore:
    def get(self) -> _FixedDoctrine:
        return _FixedDoctrine()


class _StubSignInCodes(FakeSignInCodes):
    """The shared fake with one twist: a delivery that can hang, be watched or raise."""

    def __init__(self, *, managed: bool = True) -> None:
        super().__init__(managed=managed)
        self.block_event: asyncio.Event | None = None
        self.started_event: asyncio.Event | None = None
        self.cancelled = 0
        self.raise_on_deliver = False

    async def record_request(
        self, *, challenge_id: uuid.UUID, identifier: str, platform: str, purpose: str,
    ) -> None:
        await super().record_request(
            challenge_id=challenge_id, identifier=identifier, platform=platform, purpose=purpose)
        if self.started_event is not None:
            self.started_event.set()
        if self.block_event is not None:
            try:
                await self.block_event.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if self.raise_on_deliver:
            raise RuntimeError(f"send failed for {identifier} challenge {challenge_id}")


class _FailingRecordBindingStore(FakeBindingStore):
    """Fails `record_operation` on demand to simulate a write failure after Kratos opened."""

    fail_record = False

    async def record_operation(self, record: OperationRecord) -> Outcome:
        if self.fail_record:
            return unavailable("record-write-failed")
        return await super().record_operation(record)


async def _make_world(
    *,
    bindings: FakeBindingStore | None = None,
    codes: _StubSignInCodes | None = None,
    max_in_flight: int = 32,
) -> tuple[
    web.Application,
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeSessionAuthority,
    FakeSessionOpener,
    _StubSignInCodes,
    CodeSignIn,
    Metrics,
]:
    store = bindings if bindings is not None else FakeBindingStore()
    registry = FakeIdentityRegistry()
    authority = FakeSessionAuthority()
    opener = FakeSessionOpener(authority, lifespan=timedelta(hours=720))
    stub_codes = codes if codes is not None else _StubSignInCodes()
    metrics = Metrics()

    await store.register(
        person=ManagedPerson(person_id="person-a", lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=ACCOUNT_ID,
            person_id="person-a",
            platform="signal",
            identifiers=frozenset({PHONE}),
            state=AccountState.BOUND,
        ),
    )
    await registry.ensure_identity(external_id="person-a", traits={"display_name": "Alpha"})
    authority.admitted.add("person-a")

    sign_in = CodeSignIn(
        codes=stub_codes,
        opener=opener,
        account_sessions=AccountSessions(store, registry),
        platforms=CODE_PLATFORMS, well=every_platform_well,
        max_in_flight=max_in_flight,
    )
    app = build_public_door(
        routes=public_routes(bindings=store, sessions=authority),
        metrics=metrics,
        bindings=store,
        sessions=authority,
        sign_in=sign_in,
        portal_origin=PORTAL_ORIGIN,
    )
    return app, store, registry, authority, opener, stub_codes, sign_in, metrics


def _seed_code(codes: _StubSignInCodes, challenge_id: str, code: str = "654321") -> None:
    codes.seed(challenge_id, code, PHONE, SessionBinding("person-a", "0", ACCOUNT_ID, "0"))


async def test_origin_enforcement_refuses_bad_origins_before_anything_happens(
    aiohttp_client: Any,
) -> None:
    app, _, _, _, _, codes, _, _ = await _make_world()
    client = await aiohttp_client(app)

    bad_origin_cases: list[dict[str, str]] = [
        {},
        {"Origin": "https://other.example"},
        {"Origin": "https://portal.example.evil"},
        {"Origin": "https://evil.portal.example"},
        {"Origin": "http://portal.example"},
        {"Origin": "https://portal.example:8443"},
        {"Origin": "https://portal.example/"},
        {"Origin": "null"},
    ]

    for path, payload in (
        ("/v1/sign-in/code", {"platform": "signal", "account": PHONE.value}),
        ("/v1/sign-in/session", {"challenge_id": "chal-1", "code": "654321"}),
    ):
        baseline_body: str | None = None
        for headers in bad_origin_cases:
            resp = await client.post(path, json=payload, headers=headers)
            assert resp.status == 403, (path, headers)
            text = await resp.text()
            if baseline_body is None:
                baseline_body = text
            assert text == baseline_body

        # Duplicate Origin headers are also refused identically.
        dup = await client.post(
            path,
            json=payload,
            headers=[("Origin", PORTAL_ORIGIN), ("Origin", PORTAL_ORIGIN)],
        )
        assert dup.status == 403
        assert await dup.text() == baseline_body

    # Nothing reached CodeSignIn on any refused Origin.
    await asyncio.sleep(0)
    assert codes.deliveries == []

    # Positive control: exact Origin succeeds.
    ok = await client.post(
        "/v1/sign-in/code",
        json={"platform": "signal", "account": PHONE.value},
        headers={"Origin": PORTAL_ORIGIN},
    )
    assert ok.status == 202


def test_the_public_door_needs_an_exact_origin_and_managed_identity() -> None:
    bindings = FakeBindingStore()
    registry = FakeIdentityRegistry()
    authority = FakeSessionAuthority()
    opener = FakeSessionOpener(authority)

    # File-identity OTP (managed=False) cannot build CodeSignIn.
    with pytest.raises(ValueError, match="managed"):
        CodeSignIn(
            codes=_StubSignInCodes(managed=False),
            opener=opener,
            account_sessions=AccountSessions(bindings, registry),
            platforms=CODE_PLATFORMS, well=every_platform_well,
        )

    sign_in = CodeSignIn(
        codes=_StubSignInCodes(managed=True),
        opener=opener,
        account_sessions=AccountSessions(bindings, registry),
        platforms=CODE_PLATFORMS, well=every_platform_well,
    )

    # Public door with sign-in steps refuses missing, wildcard, path, or non-http portal_origin.
    for bad_origin in (
        None, "", "*", "https://*.portal.example", "https://portal.example/",
        "https://portal.example/app", "ftp://portal.example", "null",
    ):
        with pytest.raises(ValueError, match="portal_origin"):
            build_public_door(
                routes=public_routes(bindings=bindings, sessions=authority),
                metrics=Metrics(),
                bindings=bindings,
                sessions=authority,
                sign_in=sign_in,
                portal_origin=bad_origin,
            )


async def test_many_who_ask_at_once_where_a_code_can_go_cost_one_look() -> None:
    looks = []

    async def _well() -> tuple[str, ...]:
        looks.append(1)
        await asyncio.sleep(0)
        return ("signal",)

    authority = FakeSessionAuthority()
    sign_in = CodeSignIn(
        codes=_StubSignInCodes(), opener=FakeSessionOpener(authority),
        account_sessions=AccountSessions(FakeBindingStore(), FakeIdentityRegistry()),
        platforms=CODE_PLATFORMS, well=_well, well_for_seconds=60)
    assert set(await asyncio.gather(*(sign_in.sendable() for _ in range(50)))) == {("signal",)}
    assert len(looks) == 1


async def test_a_look_that_takes_longer_than_it_is_kept_still_serves_the_next(monkeypatch) -> None:
    looks = []

    async def _slow() -> tuple[str, ...]:
        looks.append(1)
        await asyncio.sleep(0.05)
        return ("signal",)

    async def _hangs() -> tuple[str, ...]:
        await asyncio.Event().wait()
        return ("signal",)

    def _sign_in(well, kept: float) -> CodeSignIn:
        return CodeSignIn(
            codes=_StubSignInCodes(), opener=FakeSessionOpener(FakeSessionAuthority()),
            account_sessions=AccountSessions(FakeBindingStore(), FakeIdentityRegistry()),
            platforms=CODE_PLATFORMS, well=well, well_for_seconds=kept)

    slow = _sign_in(_slow, 0.04)
    assert set(await asyncio.gather(*(slow.sendable() for _ in range(10)))) == {("signal",)}
    assert len(looks) == 1
    monkeypatch.setattr("nora.people.app.sign_in._LOOK_SECONDS", 0.01)
    assert await _sign_in(_hangs, 60).sendable() == ()


async def test_malformed_body_is_400_and_large_body_is_refused_before_read_whole() -> None:
    app, _, _, _, _, codes, _, _ = await _make_world()
    runner = await serve(app, 0, host="127.0.0.1")
    try:
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        origin = {"Origin": PORTAL_ORIGIN}
        import aiohttp

        async with aiohttp.ClientSession() as http:
            for path, body in (
                ("/v1/sign-in/code", b"not-json"),
                ("/v1/sign-in/code", b"[]"),
                ("/v1/sign-in/code", b'{"platform":"discord","account":"+15550101111"}'),
                ("/v1/sign-in/code", b'{"platform":"signal","account":"   "}'),
                ("/v1/sign-in/code", b'{"platform":"signal","account":"a","extra":1}'),
                ("/v1/sign-in/session", b'{"challenge_id":"c","code":123456}'),
                ("/v1/sign-in/session", b'{"challenge_id":"   ","code":"123456"}'),
                ("/v1/sign-in/session", b'{"challenge_id":"c"}'),
            ):
                async with http.post(
                    f"{base}{path}",
                    data=body,
                    headers={**origin, "Content-Type": "application/json"},
                ) as resp:
                    assert resp.status == 400, (path, body)
                    assert await resp.json() == {"error": "bad_request"}

            # Large body with Content-Length is refused immediately with 413.
            big = b'{"platform":"signal","account":"' + (b"x" * 10_000) + b'"}'
            async with http.post(
                f"{base}/v1/sign-in/code", data=big, headers=origin,
            ) as resp:
                assert resp.status == 413
                assert await resp.json() == {"error": "payload_too_large"}

            # Streaming chunked body (no Content-Length) is refused before all chunks are consumed.
            chunks_yielded = 0

            async def _huge_stream() -> AsyncIterator[bytes]:
                nonlocal chunks_yielded
                for _ in range(100):
                    chunks_yielded += 1
                    yield b"a" * 2048
                    await asyncio.sleep(0.01)

            try:
                async with http.post(
                    f"{base}/v1/sign-in/code", data=_huge_stream(), headers=origin,
                ) as resp:
                    assert resp.status == 413
            except aiohttp.ClientError:
                # Server closing the socket early once over the limit also proves it stopped early.
                pass
            assert chunks_yielded < 50
            assert codes.deliveries == []
    finally:
        await runner.cleanup()


async def test_signing_in_again_ends_the_session_the_browser_held_and_a_refused_try_ends_none(
    aiohttp_client: Any,
) -> None:
    app, _, _, authority, _, codes, _, _ = await _make_world()
    client = await aiohttp_client(app)

    async def sign_in(challenge: str, code: str, held: str | None = None) -> tuple[int, str]:
        _seed_code(codes, challenge, "112233")
        cookie = {} if held is None else {"Cookie": f"{SESSION_COOKIE_NAME}={held}"}
        answer = await client.post(
            "/v1/sign-in/session", json={"challenge_id": challenge, "code": code},
            headers={"Origin": PORTAL_ORIGIN, **cookie})
        given = answer.cookies.get(SESSION_COOKIE_NAME)
        return answer.status, given.value if given is not None else ""

    def live() -> set[str]:
        return {token for token, session in authority.by_token.items() if session.active}

    _, elsewhere = await sign_in("chal-phone", "112233")
    _, first = await sign_in("chal-first", "112233")
    assert (await sign_in("chal-wrong", "000000", held=first))[0] == 401
    assert live() == {elsewhere, first}
    status, second = await sign_in("chal-second", "112233", held=first)
    assert (status, live()) == (200, {elsewhere, second})


async def test_cookie_attributes_header_conflict_and_private_door_cookie_isolation(
    aiohttp_client: Any,
) -> None:
    app, _, _, _, _, codes, _, _ = await _make_world()
    client = await aiohttp_client(app)

    _seed_code(codes, "chal-cookie", "112233")
    redeem = await client.post(
        "/v1/sign-in/session",
        json={"challenge_id": "chal-cookie", "code": "112233"},
        headers={"Origin": PORTAL_ORIGIN},
    )
    assert redeem.status == 200
    assert redeem.headers.get("Cache-Control") == "no-store"
    raw_body = await redeem.text()
    set_cookie_headers = redeem.headers.getall("Set-Cookie")
    assert len(set_cookie_headers) == 1
    set_cookie = set_cookie_headers[0]
    cookie = redeem.cookies[SESSION_COOKIE_NAME]
    token = cookie.value
    assert token and token not in raw_body
    assert cookie["path"] == "/"
    assert cookie["httponly"] is True
    assert cookie["secure"] is True
    assert cookie["samesite"] == "Lax"
    assert not cookie["domain"]
    assert "Domain=" not in set_cookie
    assert 719 * 3600 < int(cookie["max-age"]) <= 720 * 3600

    # Cookie alone works on the public door.
    by_cookie = await client.get(
        "/v1/management/sessions",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
    )
    assert by_cookie.status == 200
    assert (await by_cookie.json())["payload"]["items"][0]["method"] == "code"

    # Authorization alone works (even alongside an unrelated cookie).
    by_header = await client.get(
        "/v1/management/sessions",
        headers={"Authorization": f"Bearer {token}", "Cookie": "theme=dark"},
    )
    assert by_header.status == 200

    # Cookie AND Authorization together are refused (401).
    both = await client.get(
        "/v1/management/sessions",
        headers={
            "Authorization": f"Bearer {token}",
            "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        },
    )
    assert both.status == 401
    assert await both.json() == {"error": "unauthorized"}

    # Both together are refused on the sign-in steps too, before a code is sent or spent.
    _seed_code(codes, "chal-both", "445566")
    deliveries = len(codes.deliveries)
    for path, body in (
        ("/v1/sign-in/code", {"platform": "signal", "account": PHONE.value}),
        ("/v1/sign-in/session", {"challenge_id": "chal-both", "code": "445566"}),
    ):
        refused = await client.post(path, json=body, headers={
            "Origin": PORTAL_ORIGIN, "Authorization": f"Bearer {token}",
            "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        })
        assert refused.status == 401, path
        assert "Set-Cookie" not in refused.headers
    assert len(codes.deliveries) == deliveries
    assert ("chal-both", "445566") in codes.valid_codes

    # Every other unauthenticated path (including wrong methods on sign-in paths) stays 401.
    for method, path in (
        ("GET", "/v1/sign-in/code"),
        ("GET", "/v1/sign-in/session"),
        ("POST", "/v1/sign-in/other"),
        ("GET", "/v1/management/sessions"),
        ("GET", "/v1/contract"),
        ("GET", "/v1/unknown"),
    ):
        resp = await client.request(method, path)
        assert resp.status == 401, (method, path)
        assert await resp.json() == {"error": "unauthorized"}

    # Private door ignores cookies completely.
    deps = SimpleNamespace(
        registry=AdapterRegistry(adapters={}, identities={}),
        record_store=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore(),
    )
    priv_app = build_private_door(routes=private_routes(deps), metrics=Metrics(), token=OP_TOKEN)
    priv_client = await aiohttp_client(priv_app)
    assert (
        await priv_client.get(
            "/v1/system/health",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}={OP_TOKEN}"},
        )
    ).status == 401
    assert (
        await priv_client.get(
            "/v1/system/health",
            headers={
                "Authorization": f"Bearer {OP_TOKEN}",
                "Cookie": f"{SESSION_COOKIE_NAME}=anything",
            },
        )
    ).status == 200
    for step in ("code", "session"):
        assert (await priv_client.post(
            f"/v1/sign-in/{step}", json={}, headers={"Origin": PORTAL_ORIGIN})).status == 401


async def test_contract_document_lists_sign_in_steps_apart_from_contracts(
    aiohttp_client: Any,
) -> None:
    app, bindings, _, authority, _, codes, _, _ = await _make_world()
    client = await aiohttp_client(app)

    _seed_code(codes, "chal-doc", "223344")
    redeem = await client.post(
        "/v1/sign-in/session",
        json={"challenge_id": "chal-doc", "code": "223344"},
        headers={"Origin": PORTAL_ORIGIN},
    )
    token = redeem.cookies[SESSION_COOKIE_NAME].value

    doc_resp = await client.get("/v1/contract", headers={"Authorization": f"Bearer {token}"})
    assert doc_resp.status == 200
    doc = await doc_resp.json()

    router_pairs = {
        (route.method.lower(), route.resource.canonical)
        for route in app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    doc_pairs = {
        (method.lower(), path)
        for path, methods in doc["paths"].items()
        for method in methods
    }
    assert doc_pairs == router_pairs
    assert ("post", "/v1/sign-in/code") in doc_pairs
    assert ("post", "/v1/sign-in/session") in doc_pairs

    for step_name in ("code", "session"):
        entry = doc["paths"][f"/v1/sign-in/{step_name}"]["post"]
        assert entry["x-nora-kind"] == "sign_in_step"
        assert entry["x-nora-step"] == step_name
        assert "x-nora-contract" not in entry
        assert "x-nora-collection" not in entry
        assert "x-nora-callers" not in entry
        assert f"sign_in.{step_name}.request" in doc["components"]["schemas"]
        assert f"sign_in.{step_name}.response" in doc["components"]["schemas"]

    # A public door without sign-in steps lists none.
    plain_app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=authority),
        metrics=Metrics(),
        bindings=bindings,
        sessions=authority,
    )
    plain_client = await aiohttp_client(plain_app)
    plain_doc = await (
        await plain_client.get("/v1/contract", headers={"Authorization": f"Bearer {token}"})
    ).json()
    assert "/v1/sign-in/code" not in plain_doc["paths"]
    assert "/v1/sign-in/session" not in plain_doc["paths"]


async def test_hanging_send_does_not_block_response_is_bounded_and_cancels_on_close(
    aiohttp_client: Any,
) -> None:
    codes = _StubSignInCodes()
    codes.block_event = asyncio.Event()
    codes.started_event = asyncio.Event()
    app, _, _, _, _, _, _, _ = await _make_world(codes=codes, max_in_flight=2)
    client = await aiohttp_client(app)

    # First two requests spawn background tasks that block on block_event, yet return 202 at once.
    r1 = await asyncio.wait_for(
        client.post(
            "/v1/sign-in/code",
            json={"platform": "signal", "account": PHONE.value},
            headers={"Origin": PORTAL_ORIGIN},
        ),
        timeout=60,
    )
    r2 = await asyncio.wait_for(
        client.post(
            "/v1/sign-in/code",
            json={"platform": "signal", "account": "+15550109999"},
            headers={"Origin": PORTAL_ORIGIN},
        ),
        timeout=60,
    )
    # Third request hits max_in_flight=2: still returns 202 without waiting or exceeding the bound.
    r3 = await asyncio.wait_for(
        client.post(
            "/v1/sign-in/code",
            json={"platform": "signal", "account": "+15550108888"},
            headers={"Origin": PORTAL_ORIGIN},
        ),
        timeout=60,
    )
    for resp in (r1, r2, r3):
        assert resp.status == 202
        body = await resp.json()
        assert set(body) == {"challenge_id"}
        assert uuid.UUID(body["challenge_id"])

    await asyncio.wait_for(codes.started_event.wait(), timeout=10)
    await asyncio.sleep(0)
    assert len(codes.deliveries) == 2
    assert codes.cancelled == 0  # no answer waited for a send and gave it up

    # Closing the door cancels the hanging background tasks cleanly.
    await client.close()
    assert codes.cancelled == 2


async def test_a_full_queue_of_code_requests_is_logged_once_and_once_when_it_is_free_again(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    codes = _StubSignInCodes()
    app, _, _, _, _, _, _, _ = await _make_world(codes=codes, max_in_flight=2)
    client = await aiohttp_client(app)

    async def ask() -> None:
        resp = await client.post("/v1/sign-in/code", headers={"Origin": PORTAL_ORIGIN},
                                 json={"platform": "signal", "account": PHONE.value})
        assert resp.status == 202

    def said() -> list[str]:
        return [f"{r.levelname} {r.getMessage()}" for r in caplog.records
                if "code requests" in r.getMessage()]

    once = ["WARNING sign-in code requests skipped: 2 are being recorded",
            "INFO sign-in code requests taken again"]
    with caplog.at_level(logging.INFO):
        for fills in (1, 2):
            codes.block_event = asyncio.Event()
            for _ in range(5):
                await ask()
            assert said() == (once * fills)[:-1]
            codes.block_event.set()
            async with asyncio.timeout(30):
                while said() != once * fills:  # noqa: ASYNC110 — said by a done task
                    await asyncio.sleep(0)
    assert len(codes.deliveries) == 4  # the skipped ones are not recorded later


async def test_recording_failure_ends_the_session_kratos_just_opened(
    aiohttp_client: Any,
) -> None:
    bindings = _FailingRecordBindingStore()
    app, _, _, authority, _, codes, _, _ = await _make_world(bindings=bindings)
    client = await aiohttp_client(app)

    bindings.fail_record = True
    _seed_code(codes, "chal-rec-fail", "334455")
    resp = await client.post(
        "/v1/sign-in/session",
        json={"challenge_id": "chal-rec-fail", "code": "334455"},
        headers={"Origin": PORTAL_ORIGIN},
    )
    assert resp.status == 503
    assert await resp.json() == {"error": "unavailable"}
    assert SESSION_COOKIE_NAME not in resp.cookies
    # The session was opened then immediately ended: zero active sessions remain.
    assert len(authority.by_token) == 1
    opened_token = next(iter(authority.by_token))
    assert (await authority.whoami(opened_token))[0].status.value == "denied"
    assert (
        await client.get(
            "/v1/management/sessions",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}={opened_token}"},
        )
    ).status == 401


class _BlockingRecordBindingStore(FakeBindingStore):
    """Holds the account record open, as a slow database would."""

    def __init__(self) -> None:
        super().__init__()
        self.reached = asyncio.Event()

    async def record_operation(self, record: Any) -> Any:
        self.reached.set()
        await asyncio.Event().wait()


async def test_a_sign_in_cut_off_while_recording_leaves_no_session_behind() -> None:
    bindings = _BlockingRecordBindingStore()
    _, _, _, authority, _, codes, sign_in, _ = await _make_world(bindings=bindings)
    _seed_code(codes, "chal-cut", "556677")
    cut = asyncio.create_task(sign_in.redeem(challenge_id="chal-cut", code="556677"))
    await asyncio.wait_for(bindings.reached.wait(), 5)
    assert len(authority.by_token) == 1
    cut.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cut
    opened_token = next(iter(authority.by_token))
    assert (await authority.whoami(opened_token))[0].status.value == "denied"


async def test_secrets_never_appear_in_logs_metrics_traces_or_wrong_answers(
    aiohttp_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    account_canary = "+15550107777"
    code_canary = "918273"
    challenge_canary = "chal-secret-canary-4e5f"

    codes = _StubSignInCodes()
    codes.raise_on_deliver = True
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    try:
        app, _, _, _, _, _, _, metrics = await _make_world(codes=codes)
        client = await aiohttp_client(app)

        with caplog.at_level(logging.DEBUG):
            r_code = await client.post(
                "/v1/sign-in/code",
                json={"platform": "signal", "account": account_canary},
                headers={"Origin": PORTAL_ORIGIN},
            )
            assert r_code.status == 202
            returned_challenge = (await r_code.json())["challenge_id"]
            await asyncio.sleep(0.02)

            # Wrong code refusal
            r_bad = await client.post(
                "/v1/sign-in/session",
                json={"challenge_id": challenge_canary, "code": code_canary},
                headers={"Origin": PORTAL_ORIGIN},
            )
            assert r_bad.status == 401
            bad_text = await r_bad.text()

            # Valid code redeem
            _seed_code(codes, challenge_canary, code_canary)
            r_ok = await client.post(
                "/v1/sign-in/session",
                json={"challenge_id": challenge_canary, "code": code_canary},
                headers={"Origin": PORTAL_ORIGIN},
            )
            assert r_ok.status == 200
            ok_text = await r_ok.text()
            token_canary = r_ok.cookies[SESSION_COOKIE_NAME].value

            # Read sessions with cookie
            r_sess = await client.get(
                "/v1/management/sessions",
                headers={"Cookie": f"{SESSION_COOKIE_NAME}={token_canary}"},
            )
            assert r_sess.status == 200
            sess_text = await r_sess.text()

            # Unavailable check
            codes.down = True
            r_down = await client.post(
                "/v1/sign-in/session",
                json={"challenge_id": challenge_canary, "code": code_canary},
                headers={"Origin": PORTAL_ORIGIN},
            )
            assert r_down.status == 503
            down_text = await r_down.text()

        rendered_metrics = metrics.render()
        spans_text = repr([
            (sp.name, dict(sp.attributes or {}), [ev.attributes for ev in sp.events])
            for sp in exporter.get_finished_spans()
        ])
        for secret in (
            account_canary, code_canary, challenge_canary, returned_challenge, token_canary,
        ):
            assert secret not in caplog.text
            assert secret not in rendered_metrics
            assert secret not in spans_text
            assert secret not in bad_text
            assert secret not in ok_text
            assert secret not in sess_text
            assert secret not in down_text
    finally:
        provider.shutdown()
