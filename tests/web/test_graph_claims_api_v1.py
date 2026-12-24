"""Web tests for `graph` `claims` (`GET /v1/graph/claims`) on Nora's public v1 API door."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from nora.agent.egress import LeakGuard, scan_reply
from nora.app.api import build_public_door, public_routes
from nora.doctrine.loader import Doctrine
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import MAX_PAGE_LIMIT
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier, room_handle
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.memory import claims_route
from nora.memory.app.subject_claims import SubjectClaimReads
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, ViewerScopes, viewer_scopes
from nora.testing import FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
CANARY = "CANARY_SECRET_TOKEN_7719"

WS = Scope(ScopeKind.WORKSPACE, "home")
UNIT_MAIN = Scope(ScopeKind.UNIT, "family")
UNIT_CLUB = Scope(ScopeKind.UNIT, "club")
UNIT_SECRET = Scope(ScopeKind.UNIT, "secret")
ROOM_A = ("signal", "room-a")
ROOM_OPEN = ("signal", "room-open")
ROOM_CLUB = ("signal", "room-club")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_OPEN = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OPEN))
SCOPE_CLUB = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_CLUB))
ADDR_MAIN = ResourceAddress(ResourceKind.UNIT, "family")
ADDR_CLUB = ResourceAddress(ResourceKind.UNIT, "club")
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
ADDR_OPEN = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-open")

TOKEN_A = "synthetic-claims-token-a"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}


def _strip_volatile(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


def _make_screen(*, content_checks: bool = False) -> Any:
    guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), CANARY)

    def _screen(text: str) -> str | None:
        return scan_reply(text, content_checks=content_checks) or guard.check(text)

    return _screen


def _raw_claim(claim_id: str, text: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": claim_id,
        "part": "fact",
        "content": text,
        "reasoning": "told",
        "origin_room": f"{ROOM_A[0]}:{ROOM_A[1]}",
        "state": "live",
        "asserted_at": NOW,
        "prediction": None,
        "window_end": None,
        "grade": None,
        "dm_origin": False,
        "evidence": [],
        "disputed_at": None,
    }
    base.update(overrides)
    return base


class _FakeSubjectReader:
    def __init__(
        self,
        claims: dict[tuple[str, str], tuple[dict[str, Any], ...]] | None = None,
        *,
        block: asyncio.Event | None = None,
    ) -> None:
        self.claims = dict(claims or {})
        self.block = block
        self.calls: list[tuple[str, str, frozenset[tuple[str, str]]]] = []

    async def __call__(
        self, *, unit: str, viewer: str, viewer_rooms: Collection[tuple[str, str]],
        newest: int | None = None,
    ) -> tuple[dict[str, Any], ...]:
        self.calls.append((unit, viewer, frozenset(viewer_rooms)))
        if self.block is not None:
            await self.block.wait()
        return self.claims.get((unit, viewer), ())


async def _register(
    bindings: FakeBindingStore,
    sessions: FakeSessionAuthority | None,
    *,
    person_id: str,
    display_name: str,
    token: str | None = None,
    lifecycle: PersonLifecycle = PersonLifecycle.ACTIVE,
) -> None:
    await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=lifecycle,
            display_name=display_name,
        ),
        account=ManagedAccount(
            account_id=f"acct-{person_id}",
            person_id=person_id,
            platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
            state=AccountState.BOUND,
        ),
    )
    if sessions is not None and token is not None:
        sessions.mint(
            token,
            PersonSession(
                session_id=f"sess-{person_id}",
                external_id=person_id,
                authenticated_at=NOW,
                expires_at=EXPIRES,
                methods=("code",),
            ),
        )


async def _publish(
    statements: FakeStatementRecord, authority: AuthorityService, *add: Statement,
) -> None:
    out = await statements.change(add=add, operation_id=f"op-{uuid4().hex[:8]}")
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE


async def _setup_world(
    *,
    reader: _FakeSubjectReader | None = None,
    grant_store: FakeGrantStore | None = None,
    content_checks: bool = False,
    with_documents: bool = False,
    room_labels: dict[tuple[str, str], str] | None = None,
) -> tuple[Any, ...]:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = grant_store if grant_store is not None else FakeGrantStore()
    topology = FakeTopologySource(
        rooms={
            SCOPE_A.id: (UNIT_MAIN.id, False),
            SCOPE_OPEN.id: (UNIT_MAIN.id, False),
            SCOPE_CLUB.id: (UNIT_CLUB.id, False),
        },
        units={UNIT_MAIN.id: WS.id, UNIT_CLUB.id: WS.id, UNIT_SECRET.id: WS.id},
        workspaces={WS.id},
        primary_unit=UNIT_MAIN.id,
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _register(bindings, None, person_id="bob", display_name="Bob")
    await _register(
        bindings, None, person_id="carol", display_name="Carol",
        lifecycle=PersonLifecycle.SUSPENDED,
    )
    await _register(bindings, None, person_id="dan", display_name="Dan")
    await bindings.hold_identity(person_id="dan", operation_id="op-hold-dan")
    await _publish(
        statements, authority,
        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
        Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
    )
    subject_reader = reader if reader is not None else _FakeSubjectReader()
    labels = room_labels if room_labels is not None else {ROOM_A: "Kitchen", ROOM_OPEN: "Lobby"}
    routes = public_routes(
        bindings=bindings,
        sessions=sessions,
        documents=FakeDocumentStore() if with_documents else None,
        topology=topology,
        authority=authority,
        room_label=lambda p, c: labels.get((p, c), ""),
        subject_claims=subject_reader,
        screen=_make_screen(content_checks=content_checks),
    )
    app = build_public_door(
        routes=routes, metrics=Metrics(), bindings=bindings, sessions=sessions,
    )
    return app, subject_reader, bindings, statements, grants, topology, authority


async def test_contract_document_matches_router_and_rejects_malformed_queries(
    aiohttp_client: Any,
) -> None:
    app, _reader, bindings, _statements, _grants, _topology, _authority = await _setup_world(
        with_documents=True,
    )
    client = await aiohttp_client(app)

    resp = await client.get("/v1/contract", headers=HEADERS_A)
    assert resp.status == 200
    doc = await resp.json()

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
    assert ("get", "/v1/graph/claims") in doc_pairs
    assert ("get", "/v1/files/documents") in doc_pairs

    claims_op = doc["paths"]["/v1/graph/claims"]["get"]
    params = {p["name"]: p for p in claims_op["parameters"]}
    assert set(params) == {"unit"}
    assert params["unit"]["required"] is True

    # Missing, blank, untrimmed, oversize, duplicate unit, cursor, limit or extra -> 400.
    for bad_qs in (
        "",
        "?unit=",
        "?unit=%20%20",
        "?unit=%20family",
        "?unit=fam%00ily",
        f"?unit={'u' * 129}",
        "?unit=family&unit=club",
        "?unit=family&cursor=e30",
        "?unit=family&limit=10",
        "?unit=family&extra=1",
    ):
        bad = await client.get(f"/v1/graph/claims{bad_qs}", headers=HEADERS_A)
        assert bad.status == 400, bad_qs
        assert await bad.json() == {"error": "bad_request"}

    # No one-item route exists on claims.
    one = await client.get("/v1/graph/claims/c1", headers=HEADERS_A)
    assert one.status == 404

    # Partial claims wiring on public_routes is refused.
    with pytest.raises(ValueError, match="provided together"):
        public_routes(
            bindings=bindings,
            sessions=FakeSessionAuthority(),
            subject_claims=_FakeSubjectReader(),
        )


async def test_viewer_scopes_grants_unit_via_view_room_open_room_or_direct_in_one_check() -> None:
    class _CountingGrants(FakeGrantStore):
        def __init__(self) -> None:
            super().__init__()
            self.ask_calls = 0

        async def ask(self, questions: Any, registry: Any) -> Any:
            self.ask_calls += 1
            return await super().ask(questions, registry)

    bindings = FakeBindingStore()
    statements = FakeStatementRecord()
    grants = _CountingGrants()
    topology = FakeTopologySource(
        rooms={
            SCOPE_A.id: (UNIT_MAIN.id, False),
            SCOPE_OPEN.id: (UNIT_MAIN.id, False),
            SCOPE_CLUB.id: (UNIT_CLUB.id, False),
        },
        units={UNIT_MAIN.id: WS.id, UNIT_CLUB.id: WS.id, UNIT_SECRET.id: WS.id},
        workspaces={WS.id},
        primary_unit=UNIT_MAIN.id,
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    await _register(bindings, None, person_id="alice", display_name="Alice")
    await _register(bindings, None, person_id="bob", display_name="Bob")
    await _register(bindings, None, person_id="erin", display_name="Erin")
    await _publish(
        statements, authority,
        Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
        Statement(Identity("bob"), Action.DIRECT, ADDR_MAIN, Effect.ALLOW, authored()),
        Statement(Identity("erin"), Action.VIEW, ADDR_CLUB, Effect.ALLOW, authored()),
    )

    grants.ask_calls = 0
    alice_scopes = await viewer_scopes("alice", topology=topology, authority=authority)
    assert isinstance(alice_scopes, ViewerScopes)
    assert grants.ask_calls == 1
    assert alice_scopes.units == frozenset({"family"})
    assert alice_scopes.rooms == frozenset({ROOM_OPEN})

    # Deny ROOM_OPEN to bob so bob only holds DIRECT on family (and no viewable room).
    await _publish(
        statements, authority,
        Statement(Identity("bob"), Action.VIEW, ADDR_OPEN, Effect.DENY, authored()),
    )
    grants.ask_calls = 0
    bob_scopes = await viewer_scopes("bob", topology=topology, authority=authority)
    assert isinstance(bob_scopes, ViewerScopes)
    assert grants.ask_calls == 1
    assert bob_scopes.units == frozenset({"family"})
    assert bob_scopes.rooms == frozenset()

    erin_scopes = await viewer_scopes("erin", topology=topology, authority=authority)
    assert isinstance(erin_scopes, ViewerScopes)
    assert erin_scopes.units == frozenset({"family", "club"})
    assert erin_scopes.rooms == frozenset({ROOM_OPEN, ROOM_CLUB})

    grants.down = True
    down_res = await viewer_scopes("alice", topology=topology, authority=authority)
    assert not isinstance(down_res, ViewerScopes)
    assert down_res.verdict is Verdict.UNAVAILABLE


async def test_claims_shaping_filtering_ordering_cap_and_source_authors(
    aiohttp_client: Any,
) -> None:
    t1 = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
    msg_ts = int(t1.timestamp() * 1000)
    claims = (
        _raw_claim("c-tie-b", "Trait tied B", part="trait", asserted_at=t2),
        _raw_claim(
            "c-tie-a", "Fact tied A", part="fact", asserted_at=t2,
            evidence=[
                {
                    "ref": "msg-bob", "kind": "message", "text": "Bob said this",
                    "said_at": msg_ts, "person_id": "bob",
                },
                {
                    "ref": "msg-carol", "kind": "message", "text": "Suspended author",
                    "said_at": msg_ts, "person_id": "carol",
                },
                {
                    "ref": "msg-dan", "kind": "message", "text": "Held author",
                    "said_at": msg_ts, "person_id": "dan",
                },
                {"ref": "msg-unseen-999", "kind": "unknown"},
            ],
        ),
        _raw_claim(
            "c-guess", "Likely runs mornings", part="guess", asserted_at=t3,
            prediction="Runs before 8am", window_end=t3 + timedelta(days=7),
            grade="confirmed", origin_room="direct message", dm_origin=True,
        ),
        _raw_claim(
            "c-disputed", "Travels next month", part="situation", asserted_at=t1,
            state="awaiting_weighing", disputed_at=t3,
        ),
        _raw_claim("c-retired", "Old job", part="fact", asserted_at=t1, state="retired"),
        _raw_claim("c-grade", "Confirmed guess", part="grade", grade="confirmed", asserted_at=t3),
        _raw_claim("c-lesson", "Operator lesson", part="lesson", asserted_at=t3),
    )
    reader = _FakeSubjectReader({("family", "alice"): claims})
    app, *_ = await _setup_world(reader=reader)
    client = await aiohttp_client(app)

    resp = await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)
    assert resp.status == 200
    body = await resp.json()
    assert body["outcome"] == "ok"
    assert body["payload"]["order"] == "asserted_at desc,id"
    assert body["payload"]["next_cursor"] is None
    assert body["payload"]["complete"] is True

    raw_json = json.dumps(body)
    assert "room-a" not in raw_json
    assert "msg-unseen-999" not in raw_json
    assert "msg-bob" not in raw_json

    items = body["payload"]["items"]
    assert [i["id"] for i in items] == [
        "c-guess", "c-tie-a", "c-tie-b", "c-disputed", "c-retired",
    ]
    by_id = {i["id"]: i for i in items}
    assert by_id["c-guess"]["from_direct_room"] is True
    assert by_id["c-guess"]["room"] is None
    assert by_id["c-guess"]["verdict"] == "confirmed"
    assert by_id["c-guess"]["prediction"] == "Runs before 8am"
    assert by_id["c-guess"]["until"] is not None

    assert by_id["c-tie-a"]["room"] == {"id": room_handle(":".join(ROOM_A)), "name": "Kitchen"}
    assert by_id["c-tie-a"]["from_direct_room"] is False
    sources = by_id["c-tie-a"]["sources"]
    assert len(sources) == 3  # unseen citation dropped, never counted
    assert sources[0]["sent_by"] == {"id": "bob", "name": "Bob"}
    assert sources[1]["sent_by"] is None  # suspended
    assert sources[2]["sent_by"] is None  # identity held
    assert sources[0]["sent_at"] == t1.isoformat().replace("+00:00", "Z")

    assert by_id["c-disputed"]["state"] == "disputed"
    assert by_id["c-disputed"]["disputed_at"] == t3.isoformat().replace("+00:00", "Z")
    assert by_id["c-retired"]["state"] == "retired"

    # Capping at MAX_PAGE_LIMIT: grades/lessons don't count toward cap; excess sets complete=False.
    exact = (
        *(
            _raw_claim(f"k-{i:03d}", f"Fact {i}", asserted_at=t1 + timedelta(seconds=i))
            for i in range(MAX_PAGE_LIMIT)
        ),
        _raw_claim("g-1", "Grade", part="grade", grade="holds"),
    )
    reader.claims[("family", "alice")] = exact
    r_exact = await (await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)).json()
    assert len(r_exact["payload"]["items"]) == MAX_PAGE_LIMIT
    assert r_exact["payload"]["complete"] is True

    over = (*exact, _raw_claim("k-overflow", "Newest", asserted_at=t3))
    reader.claims[("family", "alice")] = over
    r_over = await (await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)).json()
    assert len(r_over["payload"]["items"]) == MAX_PAGE_LIMIT
    assert r_over["payload"]["items"][0]["id"] == "k-overflow"
    assert r_over["payload"]["complete"] is False
    assert r_over["payload"]["next_cursor"] is None


@pytest.mark.parametrize("content_checks", [False, True])
async def test_coordinate_masking_and_screen_apply_under_both_modes(
    aiohttp_client: Any, content_checks: bool,
) -> None:
    msg_ts = int(NOW.timestamp() * 1000)
    lat_deg = 123456 / 10_000
    lng_deg = 789012 / 10_000
    coord = f"{lat_deg:.4f}, {lng_deg:.4f}"
    claims = (
        _raw_claim(
            "c-coord",
            f"Met near {coord} yesterday",
            part="guess",
            prediction=f"Returns to {coord} soon",
            window_end=NOW + timedelta(days=1),
            evidence=[
                {
                    "ref": "m1", "kind": "message", "text": f"Pinned at {coord}",
                    "said_at": msg_ts, "person_id": "bob",
                },
                {
                    "ref": "m2", "kind": "message", "text": f"Leaked {CANARY}",
                    "said_at": msg_ts, "person_id": "bob",
                },
            ],
        ),
        _raw_claim(
            "c-canary",
            f"Contains {CANARY} text",
            title="A name of what is withheld",
            summary="And a summary",
            part="guess",
            prediction=f"Predicts {CANARY}",
            window_end=NOW + timedelta(days=1),
        ),
        _raw_claim("c-value", "Lives by the harbour", title="Home by the harbour",
                   attribute="home", value=CANARY),
    )
    reader = _FakeSubjectReader({("family", "alice"): claims})
    app, *_ = await _setup_world(reader=reader, content_checks=content_checks)
    client = await aiohttp_client(app)

    resp = await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)
    assert resp.status == 200
    body = await resp.json()
    assert CANARY not in json.dumps(body)
    assert "12.3456" not in json.dumps(body)

    by_id = {item["id"]: item for item in body["payload"]["items"]}
    assert by_id["c-coord"]["text"] == "Met near [location withheld] yesterday"
    assert by_id["c-coord"]["prediction"] == "Returns to [location withheld] soon"
    assert [s["text"] for s in by_id["c-coord"]["sources"]] == ["Pinned at [location withheld]"]
    assert by_id["c-canary"]["text"] is None
    assert by_id["c-canary"]["prediction"] is None
    # The parts stand or fall with the note, and an attribute with its value.
    glance = ("title", "summary", "attribute", "value")
    assert [by_id["c-canary"][key] for key in glance] == [None] * 4
    assert [by_id["c-value"][key] for key in glance] == [
        "Home by the harbour", None, None, None]


async def test_a_fact_says_what_it_is_called_which_attribute_it_states_and_when_it_holds(
    aiohttp_client: Any,
) -> None:
    held = {"valid_from": NOW - timedelta(days=9), "valid_to": NOW + timedelta(days=9)}
    reader = _FakeSubjectReader({("family", "alice"): (
        _raw_claim("c-fact", "Works at a bakery, as said twice", title="Bakery job",
                   summary="Bakes.", attribute="work", value="A bakery", confidence="high", **held),
        _raw_claim("c-guess", "May move", part="guess", prediction="Moves",
                   window_end=NOW + timedelta(days=1), **held),
        _raw_claim("c-old", "Written before names"),
    )})
    app, *_ = await _setup_world(reader=reader)
    client = await aiohttp_client(app)
    body = await (await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)).json()
    by_id = {item["id"]: item for item in body["payload"]["items"]}
    keys = ("title", "summary", "attribute", "value", "confidence")
    assert [by_id["c-fact"][key] for key in keys] == [
        "Bakery job", "Bakes.", "work", "A bakery", "high"]
    assert [by_id["c-old"][key] for key in keys] == [None] * 5
    ends = {key: datetime.fromisoformat(by_id[key]["until"]) for key in ("c-fact", "c-guess")}
    assert ends == {"c-fact": NOW + timedelta(days=9), "c-guess": NOW + timedelta(days=1)}
    assert datetime.fromisoformat(by_id["c-fact"]["since"]) == NOW - timedelta(days=9)


@pytest.mark.parametrize("content_checks", [False, True])
async def test_room_labels_are_coordinate_masked_and_screened_under_both_modes(
    aiohttp_client: Any, content_checks: bool,
) -> None:
    lat_deg = 123456 / 10_000
    lng_deg = 789012 / 10_000
    coord = f"{lat_deg:.4f}, {lng_deg:.4f}"
    claims = (
        _raw_claim("c-room-coord", "Clean text", origin_room=f"{ROOM_A[0]}:{ROOM_A[1]}"),
        _raw_claim("c-room-canary", "Clean text", origin_room=f"{ROOM_OPEN[0]}:{ROOM_OPEN[1]}"),
    )
    reader = _FakeSubjectReader({("family", "alice"): claims})
    app, *_ = await _setup_world(
        reader=reader,
        content_checks=content_checks,
        room_labels={ROOM_A: f"Base {coord}", ROOM_OPEN: f"Room {CANARY}"},
    )
    client = await aiohttp_client(app)

    resp = await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)
    assert resp.status == 200
    body = await resp.json()
    raw = json.dumps(body)
    assert CANARY not in raw
    assert "12.3456" not in raw

    by_id = {item["id"]: item for item in body["payload"]["items"]}
    assert by_id["c-room-coord"]["room"]["name"] == "Base [location withheld]"
    assert by_id["c-room-canary"]["room"]["name"] is None


async def test_unknown_and_unreadable_units_are_byte_equal_nothing_found(
    aiohttp_client: Any,
) -> None:
    reader = _FakeSubjectReader({("secret", "alice"): (_raw_claim("s1", "Secret fact"),)})
    app, *_ = await _setup_world(reader=reader)
    client = await aiohttp_client(app)

    r_unreadable = await client.get("/v1/graph/claims?unit=secret", headers=HEADERS_A)
    r_unknown = await client.get("/v1/graph/claims?unit=no-such-unit", headers=HEADERS_A)
    assert r_unreadable.status == r_unknown.status == 200
    b1, b2 = await r_unreadable.json(), await r_unknown.json()
    assert b1["outcome"] == "nothing_found"
    assert b1["payload"] is None
    assert json.dumps(_strip_volatile(b1), sort_keys=True) == json.dumps(
        _strip_volatile(b2), sort_keys=True,
    )
    assert reader.calls == []


class _ChangeOnSecondAskGrantStore(FakeGrantStore):
    def __init__(self, mode: str) -> None:
        super().__init__()
        self.mode = mode
        self.arm = False
        self.calls = 0

    async def ask(self, questions: Any, registry: Any) -> Any:
        if self.arm:
            self.calls += 1
            if self.calls == 2:
                if self.mode == "down":
                    self.down = True
                elif self.mode == "revoke":
                    self._statements = frozenset(
                        st for st in self._statements if st.resource != ADDR_A
                    )
                elif self.mode == "grant":
                    self._statements = self._statements | {
                        Statement(Identity("alice"), Action.VIEW, ADDR_CLUB, Effect.ALLOW,
                                  authored()),
                    }
        return await super().ask(questions, registry)


@pytest.mark.parametrize("mode", ["revoke", "grant", "down"])
async def test_access_change_or_outage_between_checks_returns_503(
    aiohttp_client: Any, mode: str,
) -> None:
    grants = _ChangeOnSecondAskGrantStore(mode)
    reader = _FakeSubjectReader({("family", "alice"): (_raw_claim("c1", "Visible fact"),)})
    app, *_ = await _setup_world(reader=reader, grant_store=grants)
    client = await aiohttp_client(app)

    # Positive control before arming.
    pos = await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)
    assert pos.status == 200 and (await pos.json())["outcome"] == "ok"

    grants.calls = 0
    grants.arm = True
    resp = await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)
    body = await resp.json()
    assert grants.calls == 2
    assert resp.status == 503
    assert body["outcome"] == "unavailable"
    assert body["payload"] is None
    assert "Visible fact" not in json.dumps(body)


async def _read_with(screen: Any, *, access: Any = None, claims: int = 30) -> Any:
    _, _, bindings, _, _, topology, authority = await _setup_world()
    reader = _FakeSubjectReader({(UNIT_MAIN.id, "alice"): tuple(
        _raw_claim(f"claim-{n:02d}", f"generated {n}") for n in range(claims))})

    async def _scopes(viewer: str) -> Any:
        held = await viewer_scopes(viewer, topology=topology, authority=authority)
        return held if access is None else access(held)

    return await SubjectClaimReads(
        read=reader, bindings=bindings, viewer_access=_scopes, screen=screen,
    ).list_claims("alice", unit=UNIT_MAIN.id)


async def test_a_long_page_lets_other_requests_run_while_its_texts_are_screened() -> None:
    turns, seen = 0, []

    async def _others() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    def _slow(_text: str) -> None:
        time.sleep(0.004)  # what screening takes of the loop, which nothing can interrupt
        seen.append(turns)

    others = asyncio.create_task(_others())
    try:
        read = await _read_with(_slow)
    finally:
        others.cancel()
    assert [item.id for item in read.payload.items] == [f"claim-{n:02d}" for n in range(30)]
    longest = max(seen.count(turn) for turn in set(seen))
    assert longest <= 5  # texts between two turns of the others, of the 30 and more


async def test_access_lost_while_the_texts_are_screened_releases_nothing() -> None:
    screened: list[str] = []

    def _access(held: ViewerScopes) -> ViewerScopes:
        return replace(held, rooms=frozenset()) if screened else held

    kept = await _read_with(lambda _text: None, access=_access)
    assert len(kept.payload.items) == 30
    lost = await _read_with(screened.append, access=_access)
    assert (lost.outcome.value, lost.payload) == ("unavailable", None)


async def test_read_timeout_returns_503_unavailable(aiohttp_client: Any) -> None:
    blocker = asyncio.Event()
    reader = _FakeSubjectReader(block=blocker)
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT_MAIN.id, False)},
        units={UNIT_MAIN.id: WS.id},
        workspaces={WS.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _publish(
        statements, authority,
        Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
    )
    route = claims_route(
        read=reader,
        bindings=bindings,
        viewer_access=lambda v: viewer_scopes(v, topology=topology, authority=authority),
        screen=_make_screen(),
        read_timeout=0.05,
    )
    app = build_public_door(
        routes=(route,), metrics=Metrics(), bindings=bindings, sessions=sessions,
    )
    client = await aiohttp_client(app)

    resp = await client.get("/v1/graph/claims?unit=family", headers=HEADERS_A)
    body = await resp.json()
    assert resp.status == 503
    assert body["outcome"] == "unavailable"
    assert body["payload"] is None
