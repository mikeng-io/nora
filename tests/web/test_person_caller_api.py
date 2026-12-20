"""Web tests for Nora's public v1 API door, person caller checks and `management` `sessions`."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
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
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    PersonLifecycle,
    complete,
    denied,
    unavailable,
)
from nora.obs.health_api import health_route
from nora.obs.metrics import Metrics
from nora.people import PersonSession, SessionAuthority, sessions_route
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.testing.managed import FakeBindingStore

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
OP_TOKEN = "synthetic-operator-token-pub-001"  # noqa: S105 — synthetic test fixture
PERSON_A_TOKEN = "synthetic-person-a-token-001"  # noqa: S105 — synthetic test fixture
PERSON_A_SECOND_TOKEN = "synthetic-person-a-token-002"  # noqa: S105 — synthetic test fixture
PERSON_B_TOKEN = "synthetic-person-b-token-001"  # noqa: S105 — synthetic test fixture


@dataclass
class _FixedDoctrine:
    sha256: str = "a" * 64


class _FixedDoctrineStore:
    def get(self) -> _FixedDoctrine:
        return _FixedDoctrine()


class _FakeSessionAuthority(SessionAuthority):
    """In-memory session store backing public-door unit/web tests."""

    def __init__(self) -> None:
        self.by_token: dict[str, PersonSession] = {}
        self.by_person: dict[str, list[PersonSession]] = {}
        self.down = False

    def mint(self, token: str, session: PersonSession) -> None:
        self.by_token[token] = session
        if session.external_id is not None:
            self.by_person.setdefault(session.external_id, []).append(session)

    async def whoami(
        self, session_token: str
    ) -> tuple[Outcome, PersonSession | None]:
        if self.down:
            return unavailable("down"), None
        sess = self.by_token.get(session_token)
        if sess is None or not sess.active:
            return denied("unauthenticated"), None
        return complete(), sess

    async def list_sessions(
        self, *, external_id: str
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        if self.down:
            return unavailable("down"), None
        return complete(), tuple(
            s for s in self.by_person.get(external_id, ()) if s.active
        )


async def _register(store: FakeBindingStore, person_id: str, account_val: str) -> None:
    ident = Identifier("discord", "user_id", account_val)
    await store.register(
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=f"acct-{person_id}",
            person_id=person_id,
            platform="discord",
            identifiers=frozenset({ident}),
            state=AccountState.BOUND,
        ),
    )


async def test_unheld_held_and_retired_identities_are_never_served_as_a_person(
    aiohttp_client: Any,
) -> None:
    bindings = FakeBindingStore()
    sessions = _FakeSessionAuthority()
    await _register(bindings, "person-active", "disc-active")
    await _register(bindings, "person-held", "disc-held")
    await _register(bindings, "person-survivor", "disc-survivor")
    await _register(bindings, "person-former", "disc-former")
    await _register(bindings, "person-suspended", "disc-suspended")

    await bindings.hold_identity(person_id="person-held", operation_id="op-hold-1")
    await bindings.consolidate(survivor="person-survivor", former="person-former")
    await bindings.set_lifecycle(
        person_id="person-suspended", lifecycle=PersonLifecycle.SUSPENDED,
    )

    tokens = {
        "active": ("tok-active", "person-active"),
        "missing-ext": ("tok-no-ext", None),
        "unknown": ("tok-unknown", "person-not-in-bindings"),
        "held": ("tok-held", "person-held"),
        "retired": ("tok-retired", "person-former"),
        "suspended": ("tok-suspended", "person-suspended"),
    }
    for label, (tok, ext_id) in tokens.items():
        sessions.mint(
            tok,
            PersonSession(
                session_id=f"sess-{label}",
                external_id=ext_id,
                authenticated_at=NOW,
                expires_at=EXPIRES,
                methods=("code",),
            ),
        )

    app = build_public_door(
        routes=public_routes(sessions=sessions),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    client = await aiohttp_client(app)

    # Positive control: active canonical person succeeds.
    ok_resp = await client.get(
        "/v1/management/sessions",
        headers={"Authorization": "Bearer tok-active"},
    )
    assert ok_resp.status == 200
    ok_body = await ok_resp.json()
    assert ok_body["outcome"] == "ok"
    assert ok_body["scope"] == {"kind": "self"}
    assert [item["id"] for item in ok_body["payload"]["items"]] == ["sess-active"]

    # Identity Nora does not hold (no external_id or absent in bindings), held,
    # and retired (merged into another) are never served as a person.
    for key in ("missing-ext", "unknown", "held", "retired"):
        tok = tokens[key][0]
        resp = await client.get(
            "/v1/management/sessions",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert resp.status == 503, key
        assert await resp.json() == {"error": "unavailable"}

    # Suspended person is refused (401).
    susp = await client.get(
        "/v1/management/sessions",
        headers={"Authorization": "Bearer tok-suspended"},
    )
    assert susp.status == 401
    assert await susp.json() == {"error": "unauthorized"}


async def test_each_door_refuses_the_others_credential_on_real_unknown_and_contract_paths(
    aiohttp_client: Any,
) -> None:
    bindings = FakeBindingStore()
    sessions = _FakeSessionAuthority()
    await _register(bindings, "person-a", "disc-a")
    sessions.mint(
        PERSON_A_TOKEN,
        PersonSession(
            session_id="sess-a-1",
            external_id="person-a",
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )

    deps = SimpleNamespace(
        registry=AdapterRegistry(adapters={}, identities={}),
        audit=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore(),
    )
    private_app = build_private_door(
        routes=private_routes(deps),
        metrics=Metrics(),
        token=OP_TOKEN,
    )
    public_app = build_public_door(
        routes=public_routes(sessions=sessions),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    private_client = await aiohttp_client(private_app)
    public_client = await aiohttp_client(public_app)

    # Positive controls: each credential works on its own door.
    assert (
        await private_client.get(
            "/v1/system/health", headers={"Authorization": f"Bearer {OP_TOKEN}"},
        )
    ).status == 200
    assert (
        await public_client.get(
            "/v1/management/sessions",
            headers={"Authorization": f"Bearer {PERSON_A_TOKEN}"},
        )
    ).status == 200

    # Operator credential is refused on the public door everywhere.
    for path in ("/v1/management/sessions", "/v1/unknown/path", "/v1/contract"):
        resp = await public_client.get(
            path, headers={"Authorization": f"Bearer {OP_TOKEN}"},
        )
        assert resp.status == 401, path
        assert await resp.json() == {"error": "unauthorized"}

    # Person session is refused on the private door everywhere.
    for path in ("/v1/system/health", "/v1/unknown/path", "/v1/contract"):
        resp = await private_client.get(
            path, headers={"Authorization": f"Bearer {PERSON_A_TOKEN}"},
        )
        assert resp.status == 401, path
        assert await resp.json() == {"error": "unauthorized"}

    # Public door refuses operator-only routes at build time.
    with pytest.raises(ValueError, match="person routes"):
        build_public_door(
            routes=(
                health_route(
                    adapters={},
                    store=FakeRecordStore(),
                    doctrine_store=_FixedDoctrineStore(),
                ),
            ),
            metrics=Metrics(),
            bindings=bindings,
            sessions=sessions,
        )


async def test_sessions_collection_returns_only_own_active_sessions_with_current_flag(
    aiohttp_client: Any,
) -> None:
    bindings = FakeBindingStore()
    sessions = _FakeSessionAuthority()
    await _register(bindings, "person-a", "disc-a")
    await _register(bindings, "person-b", "disc-b")

    sessions.mint(
        PERSON_A_TOKEN,
        PersonSession(
            session_id="sess-a-1",
            external_id="person-a",
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )
    sessions.mint(
        PERSON_A_SECOND_TOKEN,
        PersonSession(
            session_id="sess-a-2",
            external_id="person-a",
            authenticated_at=NOW + timedelta(minutes=5),
            expires_at=EXPIRES,
            methods=("webauthn",),
        ),
    )
    sessions.mint(
        "tok-a-ended",
        PersonSession(
            session_id="sess-a-ended",
            external_id="person-a",
            authenticated_at=NOW - timedelta(hours=1),
            expires_at=NOW,
            methods=("code",),
            active=False,
        ),
    )
    sessions.mint(
        PERSON_B_TOKEN,
        PersonSession(
            session_id="sess-b-1",
            external_id="person-b",
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )

    app = build_public_door(
        routes=(sessions_route(sessions=sessions, clock=lambda: NOW),),
        metrics=Metrics(),
        bindings=bindings,
        sessions=sessions,
    )
    client = await aiohttp_client(app)

    headers_a = {"Authorization": f"Bearer {PERSON_A_TOKEN}"}
    list_resp = await client.get("/v1/management/sessions", headers=headers_a)
    assert list_resp.status == 200
    body = await list_resp.json()
    assert body["outcome"] == "ok"
    assert body["scope"] == {"kind": "self"}
    items = body["payload"]["items"]
    assert [item["id"] for item in items] == ["sess-a-1", "sess-a-2"]
    for item in items:
        assert set(item) == {"id", "opened_at", "expires_at", "method", "current"}
    assert items[0]["current"] is True and items[0]["method"] == "code"
    assert items[1]["current"] is False and items[1]["method"] == "webauthn"

    # Reading one's own session by id succeeds; reading another person's is nothing_found.
    own_resp = await client.get("/v1/management/sessions/sess-a-1", headers=headers_a)
    assert own_resp.status == 200
    own_body = await own_resp.json()
    assert own_body["outcome"] == "ok"
    assert own_body["payload"]["id"] == "sess-a-1"
    assert own_body["payload"]["current"] is True

    other_resp = await client.get("/v1/management/sessions/sess-b-1", headers=headers_a)
    absent_resp = await client.get("/v1/management/sessions/no-such-id", headers=headers_a)
    assert other_resp.status == absent_resp.status == 200
    other_body = await other_resp.json()
    absent_body = await absent_resp.json()
    assert other_body["outcome"] == absent_body["outcome"] == "nothing_found"
    assert other_body["payload"] is None


async def test_planted_session_token_never_appears_in_logs_metrics_traces_or_answers(
    aiohttp_client: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    planted_ok = "planted-session-ok-canary-9f3a"
    planted_bad = "planted-session-bad-canary-4b2c"
    planted_down = "planted-session-down-canary-7e1d"

    bindings = FakeBindingStore()
    sessions = _FakeSessionAuthority()
    await _register(bindings, "person-a", "disc-a")
    sessions.mint(
        planted_ok,
        PersonSession(
            session_id="sess-a-1",
            external_id="person-a",
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code",),
        ),
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    metrics = Metrics()
    try:
        app = build_public_door(
            routes=public_routes(sessions=sessions),
            metrics=metrics,
            bindings=bindings,
            sessions=sessions,
        )
        client = await aiohttp_client(app)

        answers: list[str] = []
        with caplog.at_level(logging.DEBUG):
            r_ok = await client.get(
                "/v1/management/sessions",
                headers={"Authorization": f"Bearer {planted_ok}"},
            )
            assert r_ok.status == 200
            answers.append(await r_ok.text())

            r_bad = await client.get(
                "/v1/management/sessions",
                headers={"Authorization": f"Bearer {planted_bad}"},
            )
            assert r_bad.status == 401
            answers.append(await r_bad.text())

            sessions.down = True
            r_down = await client.get(
                "/v1/management/sessions",
                headers={"Authorization": f"Bearer {planted_down}"},
            )
            assert r_down.status == 503
            answers.append(await r_down.text())

        rendered_metrics = metrics.render()
        spans_text = repr([
            (sp.name, dict(sp.attributes or {}), [ev.attributes for ev in sp.events])
            for sp in exporter.get_finished_spans()
        ])
        for canary in (planted_ok, planted_bad, planted_down):
            assert canary not in caplog.text
            assert canary not in rendered_metrics
            assert canary not in spans_text
            for answer in answers:
                assert canary not in answer
    finally:
        provider.shutdown()
