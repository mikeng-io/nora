"""Web tests for Nora's public v1 API door, person caller checks and `management` `sessions`."""

from __future__ import annotations

import logging
from collections.abc import Collection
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
from nora.domain.authentication import PersonSession, RoomAuthentication
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    PersonStanding,
    Verdict,
)
from nora.obs.health_api import health_route
from nora.obs.metrics import Metrics
from nora.people import AccountSessions, sessions_route
from nora.platform.registry import AdapterRegistry
from nora.testing import FakeRecordStore
from nora.testing.managed import FakeBindingStore
from nora.testing.managed_registry import FakeIdentityRegistry
from nora.testing.session_authority import FakeSessionAuthority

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
    sessions = FakeSessionAuthority()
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
        routes=public_routes(bindings=bindings, sessions=sessions),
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

    # Held, and retired (merged into another): who is asking cannot be relied on.
    for key in ("held", "retired"):
        resp = await client.get(
            "/v1/management/sessions",
            headers={"Authorization": f"Bearer {tokens[key][0]}"},
        )
        assert resp.status == 503, key
        assert await resp.json() == {"error": "unavailable"}

    # An identity Kratos holds and Nora does not: she answered, and it is nobody she knows.
    for key in ("missing-ext", "unknown"):
        resp = await client.get(
            "/v1/management/sessions",
            headers={"Authorization": f"Bearer {tokens[key][0]}"},
        )
        assert resp.status == 401, key
        assert await resp.json() == {"error": "unauthorized"}

    # Suspended person is refused (401).
    susp = await client.get(
        "/v1/management/sessions",
        headers={"Authorization": "Bearer tok-suspended"},
    )
    assert susp.status == 401
    assert await susp.json() == {"error": "unauthorized"}


class _MergesMidCheck(FakeBindingStore):
    """Merges `merge[0]` into `merge[1]` once a session or account named the first, just before the
    person is read, as a concurrent link would."""

    merge: tuple[str, str] | None = None

    async def standings_of(self, person_ids: Collection[str]) -> dict[str, PersonStanding]:
        if self.merge is not None:
            (former, survivor), self.merge = self.merge, None
            assert (await self.consolidate(survivor=survivor, former=former)
                    ).status is OutcomeStatus.COMPLETE
        return await super().standings_of(person_ids)


class _EndsTheAskerDuringTheRead(FakeSessionAuthority):
    """Ends one session just before the caller's sessions are listed, as a revocation would."""

    ending: str | None = None

    async def list_sessions(
        self, *, external_id: str,
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        if self.ending is not None:
            self.end(self.ending)
        return await super().list_sessions(external_id=external_id)


class _HoldsDuringTheRead(FakeSessionAuthority):
    """Places a hold on the caller while their sessions are being listed."""

    def __init__(self, bindings: FakeBindingStore) -> None:
        super().__init__()
        self._bindings = bindings
        self.hold = False

    async def list_sessions(
        self, *, external_id: str,
    ) -> tuple[Outcome, tuple[PersonSession, ...] | None]:
        answer = await super().list_sessions(external_id=external_id)
        if self.hold:
            await self._bindings.hold_identity(person_id=external_id, operation_id="op-mid-read")
        return answer


def _session(session_id: str, external_id: str) -> PersonSession:
    return PersonSession(session_id, external_id, NOW, EXPIRES, ("code",))


async def test_a_merge_between_the_checks_never_answers_as_the_survivor(
    aiohttp_client: Any,
) -> None:
    bindings, sessions = _MergesMidCheck(), FakeSessionAuthority()
    await _register(bindings, "person-survivor", "disc-survivor")
    await _register(bindings, "person-former", "disc-former")
    sessions.mint("tok-former", _session("sess-former", "person-former"))
    sessions.mint("tok-survivor", _session("sess-survivor", "person-survivor"))
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions), metrics=Metrics(),
        bindings=bindings, sessions=sessions,
    ))
    bindings.merge = ("person-former", "person-survivor")
    response = await client.get(
        "/v1/management/sessions", headers={"Authorization": "Bearer tok-former"})
    assert response.status == 503
    assert bindings.merge is None
    assert "sess-survivor" not in await response.text()


async def test_the_portal_check_survives_a_merge_and_an_account_bound_to_nobody() -> None:
    bindings, registry = _MergesMidCheck(), FakeIdentityRegistry()
    await _register(bindings, "person-survivor", "disc-survivor")
    await _register(bindings, "person-former", "disc-former")
    for person in ("person-survivor", "person-former"):
        await registry.ensure_identity(external_id=person, traits={})
    portal = AccountSessions(bindings, registry)

    def asks(value: str) -> RoomAuthentication:
        return RoomAuthentication("room", "message-1", Identifier("discord", "user_id", value), NOW)

    allowed = await portal.check(asks("disc-former"))
    assert allowed.principal is not None
    assert allowed.principal.binding.person_id == "person-former"
    bindings.merge = ("person-former", "person-survivor")
    assert (await portal.check(asks("disc-former"))).verdict is Verdict.UNAVAILABLE
    del bindings.people["person-survivor"]
    assert (await portal.check(asks("disc-survivor"))).verdict is Verdict.UNAVAILABLE


async def test_a_session_ended_during_the_read_learns_nothing_of_the_others(
    aiohttp_client: Any,
) -> None:
    bindings, sessions = FakeBindingStore(), _EndsTheAskerDuringTheRead()
    await _register(bindings, "person-a", "disc-a")
    sessions.mint("tok-asking", _session("sess-asking", "person-a"))
    sessions.mint("tok-other", _session("sess-other", "person-a"))
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions), metrics=Metrics(),
        bindings=bindings, sessions=sessions,
    ))
    headers = {"Authorization": "Bearer tok-asking"}
    before = await client.get("/v1/management/sessions", headers=headers)
    assert "sess-other" in await before.text()
    sessions.ending = "sess-asking"
    response = await client.get("/v1/management/sessions", headers=headers)
    assert response.status == 503
    assert "sess-other" not in await response.text()


async def test_a_hold_placed_during_the_read_withholds_both_answers(aiohttp_client: Any) -> None:
    bindings = FakeBindingStore()
    sessions = _HoldsDuringTheRead(bindings)
    await _register(bindings, "person-a", "disc-a")
    sessions.mint(PERSON_A_TOKEN, _session("sess-a-1", "person-a"))
    client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions), metrics=Metrics(),
        bindings=bindings, sessions=sessions,
    ))
    headers = {"Authorization": f"Bearer {PERSON_A_TOKEN}"}
    for path in ("/v1/management/sessions", "/v1/management/sessions/sess-a-1"):
        assert (await client.get(path, headers=headers)).status == 200
        sessions.hold = True
        response = await client.get(path, headers=headers)
        assert response.status == 503
        body = await response.json()
        assert body["outcome"] == "unavailable" and body["payload"] is None
        sessions.hold = False
        await bindings.release_identity_hold(person_id="person-a", operation_id="op-mid-read")


async def test_each_door_refuses_the_others_credential_on_real_unknown_and_contract_paths(
    aiohttp_client: Any,
) -> None:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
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
        record_store=FakeRecordStore(),
        doctrine_store=_FixedDoctrineStore(),
    )
    private_app = build_private_door(
        routes=private_routes(deps),
        metrics=Metrics(),
        token=OP_TOKEN,
    )
    public_app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions),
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
    sessions = FakeSessionAuthority()
    await _register(bindings, "person-a", "disc-a")
    await _register(bindings, "person-b", "disc-b")

    sessions.mint(
        PERSON_A_TOKEN,
        PersonSession(
            session_id="sess-a-1",
            external_id="person-a",
            authenticated_at=NOW,
            expires_at=EXPIRES,
            methods=("code_recovery",),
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
        routes=(sessions_route(bindings=bindings, sessions=sessions, clock=lambda: NOW),),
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
    assert items[1]["current"] is False and items[1]["method"] == "other"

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
    sessions = FakeSessionAuthority()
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
            routes=public_routes(bindings=bindings, sessions=sessions),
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
