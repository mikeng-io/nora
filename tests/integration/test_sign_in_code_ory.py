"""Integration tests: real pinned Kratos v26.2.0, real Postgres and the real public API door."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
from nora.app.otp import OtpService
from nora.doctrine.loader import DoctrineStore
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    unavailable,
)
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.otp import SqlOtpStore
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import (
    AccountSessions,
    CodeSignIn,
    KratosSessionAuthority,
    KratosSessionOpener,
)
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from nora.persons import load_persons
from nora.testing.fakes import FakeAdapter
from nora.testing.records import FakeRecordStore
from nora.testing.sign_in_codes import CODE_PLATFORMS, every_platform_well
from tests.integration.managed_ory import _docker, kratos_service
from tests.test_doctrine_loader import write

pytestmark = pytest.mark.integration

PORTAL_ORIGIN = "https://portal.example"
ORIGIN_HEADERS = {"Origin": PORTAL_ORIGIN}
_CODE_RE = re.compile(r"\b(\d{6})\b")
SEND_INTERVAL = 0.05


class _EventFakeAdapter(FakeAdapter):
    """FakeAdapter that notifies a latch when a send arrives and can optionally block a send."""

    def __init__(self) -> None:
        super().__init__()
        self.arrived = asyncio.Event()
        self.block_event: asyncio.Event | None = None
        self.blocked_entered = asyncio.Event()
        self.cancelled = 0

    async def send(self, target: Any, text: str, *args: Any, **kwargs: Any) -> Any:
        if self.block_event is not None:
            self.blocked_entered.set()
            try:
                await self.block_event.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        result = await super().send(target, text, *args, **kwargs)
        self.arrived.set()
        return result


class _RecordingFailBindingStore(SqlBindingStore):
    """Real SqlBindingStore that can fail `record_operation` once to test rollback."""

    fail_record = False

    async def record_operation(self, record: OperationRecord) -> Outcome:
        if self.fail_record:
            return unavailable("simulated-record-failure")
        return await super().record_operation(record)


class _SpySessionOpener(KratosSessionOpener):
    """Real KratosSessionOpener that records the last opened token for rollback verification."""

    def __init__(self, *, public: KratosPublicClient, admin: KratosClient) -> None:
        super().__init__(public=public, admin=admin)
        self.last_token: str | None = None

    async def open_session(self, *, external_id: str) -> tuple[Outcome, Any]:
        outcome, opened = await super().open_session(external_id=external_id)
        if opened is not None:
            self.last_token = opened.token
        return outcome, opened


def _build_otp_service(
    *,
    tmp_path: Path,
    engine: Any,
    bindings: SqlBindingStore,
    registry: KratosIdentityRegistry,
    adapter: _EventFakeAdapter,
    metrics: Metrics,
    max_per_hour: int = 10,
) -> tuple[OtpService, FakeRecordStore]:
    identity_file = tmp_path / "identity.toml"
    identity_file.write_text("", encoding="utf-8")
    doctrine_dir = tmp_path / "doctrine"
    doctrine_dir.mkdir(exist_ok=True)
    write(
        doctrine_dir, "constraints.md", name="guardrails", order=40, body="# Guardrails\nBe kind.",
    )
    records = FakeRecordStore()
    service = OtpService(
        store=SqlOtpStore(engine),
        persons=load_persons(identity_file),
        bindings=bindings,
        registry=registry,
        adapters={"signal": adapter, "whatsapp": adapter},
        records=records,
        doctrine_store=DoctrineStore(
            doctrine_dir, canary="CANARY-SIGNIN", display_name="Nora", metrics=metrics,
        ),
        canary="CANARY-SIGNIN",
        metrics=metrics,
        secret=b"generated-sign-in-code-hmac-key!",
        ttl=timedelta(minutes=5),
        max_attempts=3,
        max_per_hour=max_per_hour,
        max_per_day=20,
        clock=lambda: datetime.now(UTC),
    )
    return service, records


async def _request_and_read_code(
    http: aiohttp.ClientSession,
    base: str,
    adapter: _EventFakeAdapter,
    *,
    platform: str,
    account: str,
) -> tuple[str, str]:
    adapter.arrived.clear()
    before_count = len(adapter.sent)
    async with http.post(
        f"{base}/v1/sign-in/code",
        json={"platform": platform, "account": account},
        headers=ORIGIN_HEADERS,
    ) as resp:
        assert resp.status == 202
        body = await resp.json()
        challenge_id = body["challenge_id"]
    await asyncio.wait_for(adapter.arrived.wait(), timeout=5.0)
    assert len(adapter.sent) == before_count + 1
    match = _CODE_RE.search(adapter.sent[-1][1])
    assert match is not None
    return challenge_id, match.group(1)


async def _admit_person(
    *,
    admin: KratosClient,
    bindings: SqlBindingStore,
    person_id: str,
    platform: str,
    identifiers: frozenset[Identifier],
) -> str:
    created, identity = await admin.create_identity(
        external_id=person_id, traits={"display_name": person_id},
    )
    assert created.status is OutcomeStatus.COMPLETE and identity is not None
    reg = await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
            kratos_identity_id=identity.kratos_identity_id,
        ),
        account=ManagedAccount(
            account_id=str(uuid.uuid4()),
            person_id=person_id,
            platform=platform,
            identifiers=identifiers,
            state=AccountState.BOUND,
        ),
    )
    assert reg.status is OutcomeStatus.COMPLETE
    return identity.kratos_identity_id


@pytest.fixture(scope="module")
def kratos_shared() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:
        yield kratos.public_url, kratos.admin_url


@pytest.fixture
async def live_world(
    clean_pg_url: str,
    kratos_shared: tuple[str, str],
    tmp_path: Path,
) -> AsyncIterator[dict[str, Any]]:
    public_url, admin_url = kratos_shared
    engine = create_sql_engine(clean_pg_url)
    async with aiohttp.ClientSession() as http:
        admin = KratosClient(http, admin_url)
        public = KratosPublicClient(http, public_url)
        bindings = _RecordingFailBindingStore(engine)
        registry = KratosIdentityRegistry(admin)
        authority = KratosSessionAuthority(public=public, admin=admin)
        opener = _SpySessionOpener(public=public, admin=admin)
        adapter = _EventFakeAdapter()
        metrics = Metrics()
        otp, records = _build_otp_service(
            tmp_path=tmp_path,
            engine=engine,
            bindings=bindings,
            registry=registry,
            adapter=adapter,
            metrics=metrics,
            max_per_hour=2,
        )
        sign_in = CodeSignIn(
            codes=otp,
            opener=opener,
            account_sessions=AccountSessions(bindings, registry),
            platforms=CODE_PLATFORMS, well=every_platform_well,
        )
        door = build_public_door(
            routes=public_routes(bindings=bindings, sessions=authority),
            metrics=metrics,
            bindings=bindings,
            sessions=authority,
            sign_in=sign_in,
            portal_origin=PORTAL_ORIGIN,
        )
        runner = await serve(door, 0, host="127.0.0.1")
        # The process holding the platforms sends what the door records.
        sender = asyncio.create_task(otp.send_forever(interval_seconds=SEND_INTERVAL))
        try:
            yield {
                "base": f"http://127.0.0.1:{runner.addresses[0][1]}",
                "http": http,
                "admin": admin,
                "public": public,
                "bindings": bindings,
                "authority": authority,
                "opener": opener,
                "adapter": adapter,
                "records": records,
                "metrics": metrics,
                "runner": runner,
                "sender": sender,
            }
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            await runner.cleanup()
            await engine.dispose()


async def test_sign_in_whole_way_second_sign_in_keeps_first_and_code_is_blanked(
    live_world: dict[str, Any],
) -> None:
    base, http = live_world["base"], live_world["http"]
    admin, bindings, adapter = live_world["admin"], live_world["bindings"], live_world["adapter"]
    records = live_world["records"]

    person_id = f"person_{uuid.uuid4().hex[:10]}"
    phone = Identifier("signal", "phone", "+15550102101")
    aci = Identifier("signal", "uuid", "b1000001-0000-4000-8000-000000000001")
    await _admit_person(
        admin=admin, bindings=bindings, person_id=person_id,
        platform="signal", identifiers=frozenset({phone, aci}),
    )

    # First sign-in: request -> read code from adapter -> redeem -> read sessions with cookie.
    chal1, code1 = await _request_and_read_code(
        http, base, adapter, platform="signal", account=phone.value,
    )
    assert records.rows
    assert all(code1 not in str(row.get("body", "")) for row in records.rows)

    async with http.post(
        f"{base}/v1/sign-in/session",
        json={"challenge_id": chal1, "code": code1},
        headers=ORIGIN_HEADERS,
    ) as r1:
        assert r1.status == 200
        raw1 = await r1.text()
        cookie1 = r1.cookies[SESSION_COOKIE_NAME]
        tok1 = cookie1.value
        assert tok1 and tok1 not in raw1
        assert cookie1["secure"] is True and cookie1["httponly"] is True
        assert cookie1["samesite"] == "Lax" and cookie1["path"] == "/"
        assert not cookie1["domain"]
        assert 719 * 3600 < int(cookie1["max-age"]) <= 720 * 3600

    async with http.get(
        f"{base}/v1/management/sessions",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={tok1}"},
    ) as s1_resp:
        assert s1_resp.status == 200
        s1_body = await s1_resp.json()
        assert s1_body["outcome"] == "ok"
        items1 = s1_body["payload"]["items"]
        assert len(items1) == 1
        assert items1[0]["method"] == "code"
        assert items1[0]["current"] is True
        sess1_id = items1[0]["id"]

    # Second sign-in does NOT end the first session.
    chal2, code2 = await _request_and_read_code(
        http, base, adapter, platform="signal", account=phone.value,
    )
    async with http.post(
        f"{base}/v1/sign-in/session",
        json={"challenge_id": chal2, "code": code2},
        headers=ORIGIN_HEADERS,
    ) as r2:
        assert r2.status == 200
        tok2 = r2.cookies[SESSION_COOKIE_NAME].value
        assert tok2 != tok1

    async with http.get(
        f"{base}/v1/management/sessions",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={tok1}"},
    ) as after_first:
        assert after_first.status == 200
        items_a = (await after_first.json())["payload"]["items"]
        assert len(items_a) == 2
        by_id_a = {item["id"]: item for item in items_a}
        assert by_id_a[sess1_id]["current"] is True
        other_id = next(sid for sid in by_id_a if sid != sess1_id)
        assert by_id_a[other_id]["current"] is False
        assert by_id_a[other_id]["method"] == "code"

    async with http.get(
        f"{base}/v1/management/sessions",
        headers={"Cookie": f"{SESSION_COOKIE_NAME}={tok2}"},
    ) as after_second:
        assert after_second.status == 200
        by_id_b = {item["id"]: item for item in (await after_second.json())["payload"]["items"]}
        assert by_id_b[other_id]["current"] is True
        assert by_id_b[sess1_id]["current"] is False


async def test_signing_in_again_in_one_browser_ends_the_session_it_held(
    live_world: dict[str, Any],
) -> None:
    base, http = live_world["base"], live_world["http"]
    phone = Identifier("signal", "phone", "+15550102909")
    await _admit_person(
        admin=live_world["admin"], bindings=live_world["bindings"],
        person_id=f"person_{uuid.uuid4().hex[:10]}", platform="signal",
        identifiers=frozenset({phone}),
    )
    tokens: list[str] = []
    for _ in range(2):
        challenge, code = await _request_and_read_code(
            http, base, live_world["adapter"], platform="signal", account=phone.value)
        held = {"Cookie": f"{SESSION_COOKIE_NAME}={tokens[-1]}"} if tokens else {}
        async with http.post(
            f"{base}/v1/sign-in/session", json={"challenge_id": challenge, "code": code},
            headers={**ORIGIN_HEADERS, **held},
        ) as answer:
            assert answer.status == 200
            tokens.append(answer.cookies[SESSION_COOKIE_NAME].value)
    for token, status in zip(tokens, (401, 200), strict=True):
        async with http.get(
            f"{base}/v1/management/sessions",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
        ) as asked:
            assert asked.status == status


async def test_refusals_open_no_session_and_failed_recording_ends_real_kratos_session(
    live_world: dict[str, Any],
) -> None:
    base, http = live_world["base"], live_world["http"]
    admin, bindings = live_world["admin"], live_world["bindings"]
    adapter, authority, opener = (
        live_world["adapter"], live_world["authority"], live_world["opener"],
    )

    # Person A: wrong code, used code, invented challenge, then suspended before redeem.
    p_a = f"person_{uuid.uuid4().hex[:10]}"
    phone_a = Identifier("signal", "phone", "+15550102201")
    aci_a = Identifier("signal", "uuid", "b2000001-0000-4000-8000-000000000001")
    kratos_a = await _admit_person(
        admin=admin, bindings=bindings, person_id=p_a,
        platform="signal", identifiers=frozenset({phone_a, aci_a}),
    )

    chal_a, code_a = await _request_and_read_code(
        http, base, adapter, platform="signal", account=phone_a.value,
    )
    wrong = "000000" if code_a != "000000" else "111111"
    for payload in (
        {"challenge_id": chal_a, "code": wrong},
        {"challenge_id": str(uuid.uuid4()), "code": code_a},
        {"challenge_id": "not-even-a-uuid", "code": "abcdef"},
    ):
        async with http.post(
            f"{base}/v1/sign-in/session", json=payload, headers=ORIGIN_HEADERS,
        ) as resp:
            assert resp.status == 401
            assert await resp.json() == {"error": "unauthorized"}
            assert SESSION_COOKIE_NAME not in resp.cookies

    # Redeem once succeeds; using the same code again is 401 and opens no second session.
    async with http.post(
        f"{base}/v1/sign-in/session",
        json={"challenge_id": chal_a, "code": code_a},
        headers=ORIGIN_HEADERS,
    ) as ok:
        assert ok.status == 200
    async with http.post(
        f"{base}/v1/sign-in/session",
        json={"challenge_id": chal_a, "code": code_a},
        headers=ORIGIN_HEADERS,
    ) as reuse:
        assert reuse.status == 401
        assert SESSION_COOKIE_NAME not in reuse.cookies

    # Suspended between request and redeem: 401, no new session.
    chal_susp, code_susp = await _request_and_read_code(
        http, base, adapter, platform="signal", account=phone_a.value,
    )
    await admin.set_state(kratos_identity_id=kratos_a, active=False)
    await bindings.set_lifecycle(person_id=p_a, lifecycle=PersonLifecycle.SUSPENDED)
    async with http.post(
        f"{base}/v1/sign-in/session",
        json={"challenge_id": chal_susp, "code": code_susp},
        headers=ORIGIN_HEADERS,
    ) as susp_resp:
        assert susp_resp.status == 401
        assert SESSION_COOKIE_NAME not in susp_resp.cookies

    # Person B: binding revoked between request and redeem -> 401, no session in Kratos.
    p_b = f"person_{uuid.uuid4().hex[:10]}"
    phone_b = Identifier("whatsapp", "phone", "+15550102202")
    await _admit_person(
        admin=admin, bindings=bindings, person_id=p_b,
        platform="whatsapp", identifiers=frozenset({phone_b}),
    )
    chal_b, code_b = await _request_and_read_code(
        http, base, adapter, platform="whatsapp", account=phone_b.value,
    )
    await bindings.revoke_binding(account=phone_b)
    async with http.post(
        f"{base}/v1/sign-in/session",
        json={"challenge_id": chal_b, "code": code_b},
        headers=ORIGIN_HEADERS,
    ) as rev_resp:
        assert rev_resp.status == 401
        assert SESSION_COOKIE_NAME not in rev_resp.cookies
    _, b_sessions = await authority.list_sessions(external_id=p_b)
    assert b_sessions == ()

    # Person C: recording account fails after Kratos opened the session -> 503 and Kratos session
    # is ended immediately so the token is refused afterwards.
    p_c = f"person_{uuid.uuid4().hex[:10]}"
    phone_c = Identifier("whatsapp", "phone", "+15550102203")
    await _admit_person(
        admin=admin, bindings=bindings, person_id=p_c,
        platform="whatsapp", identifiers=frozenset({phone_c}),
    )
    chal_c, code_c = await _request_and_read_code(
        http, base, adapter, platform="whatsapp", account=phone_c.value,
    )
    opener.last_token = None
    bindings.fail_record = True
    try:
        async with http.post(
            f"{base}/v1/sign-in/session",
            json={"challenge_id": chal_c, "code": code_c},
            headers=ORIGIN_HEADERS,
        ) as fail_resp:
            assert fail_resp.status == 503
            assert await fail_resp.json() == {"error": "unavailable"}
            assert SESSION_COOKIE_NAME not in fail_resp.cookies
    finally:
        bindings.fail_record = False

    assert opener.last_token is not None
    assert (await authority.whoami(opener.last_token))[0].status is OutcomeStatus.DENIED
    _, c_sessions = await authority.list_sessions(external_id=p_c)
    assert c_sessions == ()


async def test_hanging_unknown_and_rate_limited_requests_answer_alike_without_waiting(
    live_world: dict[str, Any],
) -> None:
    base, http = live_world["base"], live_world["http"]
    admin, bindings, adapter = live_world["admin"], live_world["bindings"], live_world["adapter"]

    # Rate-limited person (max_per_hour=2): burn 2 sends first.
    p_rl = f"person_{uuid.uuid4().hex[:10]}"
    phone_rl = Identifier("whatsapp", "phone", "+15550102301")
    await _admit_person(
        admin=admin, bindings=bindings, person_id=p_rl,
        platform="whatsapp", identifiers=frozenset({phone_rl}),
    )
    await _request_and_read_code(http, base, adapter, platform="whatsapp", account=phone_rl.value)
    await _request_and_read_code(http, base, adapter, platform="whatsapp", account=phone_rl.value)

    # Known account whose send hangs.
    p_hang = f"person_{uuid.uuid4().hex[:10]}"
    phone_hang = Identifier("whatsapp", "phone", "+15550102302")
    await _admit_person(
        admin=admin, bindings=bindings, person_id=p_hang,
        platform="whatsapp", identifiers=frozenset({phone_hang}),
    )
    adapter.block_event = asyncio.Event()
    adapter.blocked_entered.clear()

    async def _post_code(account: str) -> tuple[int, dict[str, Any]]:
        async with http.post(
            f"{base}/v1/sign-in/code",
            json={"platform": "whatsapp", "account": account},
            headers=ORIGIN_HEADERS,
        ) as resp:
            return resp.status, await resp.json()

    hang_status, hang_body = await asyncio.wait_for(_post_code(phone_hang.value), timeout=60)
    unknown_status, unknown_body = await asyncio.wait_for(_post_code("+15550109999"), timeout=60)
    rl_status, rl_body = await asyncio.wait_for(_post_code(phone_rl.value), timeout=60)

    assert hang_status == unknown_status == rl_status == 202
    assert set(hang_body) == set(unknown_body) == set(rl_body) == {"challenge_id"}
    for body in (hang_body, unknown_body, rl_body):
        assert uuid.UUID(body["challenge_id"])

    await asyncio.wait_for(adapter.blocked_entered.wait(), timeout=2.0)
    assert adapter.cancelled == 0  # no answer waited for the send and gave it up
    # Stopping the sender cancels the hanging send cleanly.
    live_world["sender"].cancel()
    await asyncio.gather(live_world["sender"], return_exceptions=True)
    assert adapter.cancelled == 1


async def test_stopped_kratos_answers_503_and_no_secret_leaks_to_logs_metrics_or_traces(
    clean_pg_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    with kratos_service() as kratos:
        async with aiohttp.ClientSession() as http:
            admin = KratosClient(http, kratos.admin_url)
            public = KratosPublicClient(http, kratos.public_url)
            bindings = SqlBindingStore(engine)
            registry = KratosIdentityRegistry(admin)
            authority = KratosSessionAuthority(public=public, admin=admin)
            opener = KratosSessionOpener(public=public, admin=admin)
            adapter = _EventFakeAdapter()
            metrics = Metrics()
            otp, _ = _build_otp_service(
                tmp_path=tmp_path,
                engine=engine,
                bindings=bindings,
                registry=registry,
                adapter=adapter,
                metrics=metrics,
            )
            person_id = f"person_{uuid.uuid4().hex[:10]}"
            phone = Identifier("whatsapp", "phone", "+15550102401")
            await _admit_person(
                admin=admin, bindings=bindings, person_id=person_id,
                platform="whatsapp", identifiers=frozenset({phone}),
            )
            sign_in = CodeSignIn(
                codes=otp,
                opener=opener,
                account_sessions=AccountSessions(bindings, registry),
                platforms=CODE_PLATFORMS, well=every_platform_well,
            )
            door = build_public_door(
                routes=public_routes(bindings=bindings, sessions=authority),
                metrics=metrics,
                bindings=bindings,
                sessions=authority,
                sign_in=sign_in,
                portal_origin=PORTAL_ORIGIN,
            )
            runner = await serve(door, 0, host="127.0.0.1")
            sender = asyncio.create_task(otp.send_forever(interval_seconds=SEND_INTERVAL))
            try:
                base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                with caplog.at_level(logging.DEBUG):
                    chal_ok, code_ok = await _request_and_read_code(
                        http, base, adapter, platform="whatsapp", account=phone.value,
                    )
                    async with http.post(
                        f"{base}/v1/sign-in/session",
                        json={"challenge_id": chal_ok, "code": code_ok},
                        headers=ORIGIN_HEADERS,
                    ) as r_ok:
                        assert r_ok.status == 200
                        ok_text = await r_ok.text()
                        token = r_ok.cookies[SESSION_COOKIE_NAME].value

                    chal_down, code_down = await _request_and_read_code(
                        http, base, adapter, platform="whatsapp", account=phone.value,
                    )
                    _docker("stop", kratos.container)

                    async with http.post(
                        f"{base}/v1/sign-in/session",
                        json={"challenge_id": chal_down, "code": code_down},
                        headers=ORIGIN_HEADERS,
                    ) as r_down:
                        assert r_down.status == 503
                        down_body = await r_down.json()
                        assert down_body == {"error": "unavailable"}
                        assert SESSION_COOKIE_NAME not in r_down.cookies

                rendered_metrics = metrics.render()
                spans_text = repr([
                    (sp.name, dict(sp.attributes or {}), [ev.attributes for ev in sp.events])
                    for sp in exporter.get_finished_spans()
                ])
                for secret in (phone.value, code_ok, code_down, chal_ok, chal_down, token):
                    assert secret not in caplog.text
                    assert secret not in rendered_metrics
                    assert secret not in spans_text
                    assert secret not in ok_text
                    assert secret not in json.dumps(down_body)
            finally:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
                await runner.cleanup()
                await engine.dispose()
                provider.shutdown()
