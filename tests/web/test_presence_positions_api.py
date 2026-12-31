"""Web and contract tests for `presence` `positions` on Nora's public v1 API door."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.agent.whereis import STALE_AFTER_MS
from nora.app.api import (
    build_private_door,
    build_public_door,
    private_routes,
    public_routes,
)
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
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    PersonStanding,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.presence import MemberPositionData, PresenceFix, WireState
from nora.domain.presence_circles import CircleObservation, CircleUnavailableError
from nora.domain.resource_registry import Conversation
from nora.location import positions_route
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, ManagedPresenceAccounts
from nora.platform.registry import AdapterRegistry
from nora.policy import Policy
from nora.testing import FakeDocumentStore, FakePresenceStore, FakeRecordStore
from nora.testing.documents import FakeDocumentReaders
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.managed_registry import FakeIdentityRegistry
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.web.own_pages import own_pages

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
EXPIRES = NOW + timedelta(hours=24)

UNIT_A = Scope(ScopeKind.UNIT, "family")
UNIT_B = Scope(ScopeKind.UNIT, "trip")
ROOM_LOC = ("signal", "room-loc")
ROOM_LOC_B = ("signal", "room-loc-b")
ROOM_NO_LOC = ("signal", "room-noloc")
ROOM_OPEN = ("signal", "room-open")
SCOPE_LOC = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_LOC))
SCOPE_LOC_B = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_LOC_B))
SCOPE_NO_LOC = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_NO_LOC))
SCOPE_OPEN = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OPEN))
ADDR_LOC = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-loc")
ADDR_LOC_B = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-loc-b")
ADDR_NO_LOC = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-noloc")
ADDR_OPEN = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-open")

TOKEN_A = "synthetic-pos-token-a"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
OP_TOKEN = "synthetic-pos-op-token"  # noqa: S105 — synthetic test fixture
OP_HEADERS = {"Authorization": f"Bearer {OP_TOKEN}"}

_COORD_KEY_RE = re.compile(r"(^|_)(lat|lng|lon|latitude|longitude|coord|coordinates)($|_)", re.I)


def _fix(
    person_id: str,
    *,
    circle_id: str = "c1",
    ts: int = NOW_MS - 60_000,
    lat: float = 22.31,
    lng: float = 114.17,
    accuracy_m: float = 12.0,
    wire_state: WireState = WireState.LIVE,
    is_driving: bool | None = False,
) -> PresenceFix:
    return PresenceFix(
        circle_id=circle_id,
        person_id=person_id,
        ts=ts,
        lat=lat,
        lng=lng,
        wire_state=wire_state,
        recorded_at=ts,
        accuracy_m=accuracy_m,
        is_driving=is_driving,
        battery=90.0,
        address="Secret Address 1",
        speed_kmh=55.0,
    )


async def _register(
    bindings: FakeBindingStore,
    sessions: FakeSessionAuthority,
    *,
    person_id: str,
    display_name: str,
    token: str | None = None,
) -> None:
    out = await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=PersonLifecycle.ACTIVE,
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
    assert out.status is OutcomeStatus.COMPLETE
    if token is not None:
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


def _walk_refs(node: Any, schemas: Mapping[str, Any], seen: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.removeprefix("#/components/schemas/")
            if name not in seen:
                seen.add(name)
                _walk_refs(schemas.get(name), schemas, seen)
        for value in node.values():
            _walk_refs(value, schemas, seen)
    elif isinstance(node, list):
        for item in node:
            _walk_refs(item, schemas, seen)


#: Everybody who may look at the room where location is on, once they are registered.
_PEOPLE = ("alice", "bob", "carol", "dan", "erin", "frank", "grace", "heidi",
           "person_planted_9914", *(f"p-{n:03d}" for n in range(MAX_PAGE_LIMIT)))


async def _build_world(
    *,
    circles_fn: Callable[[], Awaitable[Mapping[str, frozenset[str]]]] | None = None,
    store: FakePresenceStore | None = None,
    metrics: Metrics | None = None,
    clock: Callable[[], datetime] = lambda: NOW,
) -> dict[str, Any]:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={
            SCOPE_LOC.id: (UNIT_A.id, False),
            SCOPE_LOC_B.id: (UNIT_B.id, False),
            SCOPE_NO_LOC.id: (UNIT_A.id, False),
            SCOPE_OPEN.id: (UNIT_A.id, False),
        },
        units={UNIT_A.id, UNIT_B.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    presence = store if store is not None else FakePresenceStore()
    circles_state: dict[str, frozenset[str]] = {"c1": frozenset({"alice", "bob"})}

    async def _default_circles() -> Mapping[str, frozenset[str]]:
        return dict(circles_state)

    loc_units = {ROOM_LOC: UNIT_A.id, ROOM_LOC_B: UNIT_B.id, ROOM_OPEN: UNIT_A.id}
    door_metrics = metrics if metrics is not None else Metrics()
    await _register(bindings, sessions, person_id="alice", display_name="Alice", token=TOKEN_A)
    await _register(bindings, sessions, person_id="bob", display_name="Bob")
    for pid in ("alice", "bob"):
        await bindings.set_membership(
            person_id=pid, scope=SCOPE_LOC, member=True, source="authored",
        )
    out = await statements.change(
        add=(
            *(Statement(Identity(who), Action.VIEW, ADDR_LOC, Effect.ALLOW, authored())
              for who in _PEOPLE),
            Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
        ),
        operation_id="op-seed-pos",
    )
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE

    circles = circles_fn if circles_fn is not None else _default_circles
    pages = own_pages(bindings, authority, topology, circles=circles, rooms=lambda: [
        (room, unit, room in loc_units) for room, unit in (
            (ROOM_LOC, UNIT_A.id), (ROOM_LOC_B, UNIT_B.id), (ROOM_NO_LOC, UNIT_A.id),
            (ROOM_OPEN, UNIT_A.id))])
    route = positions_route(
        store=presence,
        bindings=bindings,
        clearances=pages,
        current_circles=circles,
        clock=clock,
    )
    app = build_public_door(
        routes=(route,),
        metrics=door_metrics,
        bindings=bindings,
        sessions=sessions,
    )
    return {
        "app": app,
        "bindings": bindings,
        "sessions": sessions,
        "statements": statements,
        "grants": grants,
        "topology": topology,
        "authority": authority,
        "presence": presence,
        "circles": circles_state,
        "loc_units": loc_units,
        "pages": pages,
        "metrics": door_metrics,
    }


async def test_contract_document_matches_router_coordinate_is_exclusive_and_bad_queries_are_400(
    aiohttp_client: Any,
) -> None:
    world = await _build_world()
    routes = public_routes(
        bindings=world["bindings"],
        sessions=world["sessions"],
        documents=FakeDocumentStore(),
        document_readers=FakeDocumentReaders(),
        topology=world["topology"],
        authority=world["authority"],
        room_label=lambda _p, _c: "Home",
        presence=world["presence"],
        presence_circles=lambda: _async_return(world["circles"]),
        own_clearances=world["pages"],
    )
    app = build_public_door(
        routes=routes,
        metrics=world["metrics"],
        bindings=world["bindings"],
        sessions=world["sessions"],
    )
    client = await aiohttp_client(app)

    resp = await client.get("/v1/contract", headers=HEADERS_A)
    assert resp.status == 200
    assert resp.headers.get("Cache-Control") == "no-store"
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
    assert ("get", "/v1/presence/positions") in doc_pairs

    schemas = doc["components"]["schemas"]
    assert "Coordinate" in schemas
    for path, methods in doc["paths"].items():
        for method, operation in methods.items():
            reached: set[str] = set()
            _walk_refs(operation, schemas, reached)
            if (method, path) == ("get", "/v1/presence/positions"):
                assert "Coordinate" in reached
            else:
                assert "Coordinate" not in reached, (method, path, reached)

    for schema_name, schema_body in schemas.items():
        if schema_name == "Coordinate":
            assert {"latitude", "longitude", "accuracy_m"} == set(schema_body["properties"])
            continue
        props = schema_body.get("properties", {})
        bad_fields = [k for k in props if _COORD_KEY_RE.search(k)]
        assert not bad_fields, (schema_name, bad_fields)

    # Unpaged with no query parameters or item route: limit, cursor, personId -> 400; item -> 404.
    for qs in ("?limit=5", "?cursor=abc", "?personId=alice"):
        bad = await client.get(f"/v1/presence/positions{qs}", headers=HEADERS_A)
        assert bad.status == 400, qs
        assert bad.headers.get("Cache-Control") == "no-store"
    item_resp = await client.get("/v1/presence/positions/alice", headers=HEADERS_A)
    assert item_resp.status == 404
    assert item_resp.headers.get("Cache-Control") == "no-store"

    # Private door does not serve presence positions.
    doctrine = SimpleNamespace(get=lambda: SimpleNamespace(sha256="a" * 64))
    deps = SimpleNamespace(
        registry=AdapterRegistry(), record_store=FakeRecordStore(), doctrine_store=doctrine,
    )
    priv_app = build_private_door(
        routes=private_routes(deps), metrics=Metrics(), token=OP_TOKEN,
    )
    priv_client = await aiohttp_client(priv_app)
    priv_resp = await priv_client.get("/v1/presence/positions", headers=OP_HEADERS)
    assert priv_resp.status == 404


async def _async_return(value: Any) -> Any:
    return value


async def test_public_routes_partial_dependencies_and_location_unit() -> None:
    bindings = FakeBindingStore()
    sessions = FakeSessionAuthority()
    topology = FakeTopologySource(rooms={}, units=())
    authority = AuthorityService(bindings, FakeStatementRecord(), FakeGrantStore(), topology)
    presence = FakePresenceStore()

    async def _circles() -> Mapping[str, frozenset[str]]:
        return {}

    async def _pages(_person: str, _unit: str | None = None) -> Mapping[str, Any]:
        return {}

    with pytest.raises(ValueError, match="provided together"):
        public_routes(
            bindings=bindings, sessions=sessions, presence=presence, topology=topology,
            authority=authority,
        )
    with pytest.raises(ValueError, match="provided together"):
        public_routes(
            bindings=bindings, sessions=sessions, presence=presence, own_clearances=_pages,
        )
    with pytest.raises(ValueError, match="provided together"):
        public_routes(bindings=bindings, sessions=sessions, documents=FakeDocumentStore())

    # Presence alone (without documents) succeeds.
    only_presence = public_routes(
        bindings=bindings, sessions=sessions, topology=topology, authority=authority,
        presence=presence, presence_circles=_circles, own_clearances=_pages,
    )
    assert {r.list_path for r in only_presence} == {
        "/v1/management/identities", "/v1/management/accounts",
        "/v1/management/sessions", "/v1/management/client-sign-ins",
        "/v1/management/resources", "/v1/presence/positions",
    }

    policy = Policy(
        conversations=(
            Conversation(
                platform="signal", ids=frozenset({"r-on"}), persons=frozenset({"alice"}),
                location=True, unit="family",
            ),
            Conversation(
                platform="signal", ids=frozenset({"r-off"}), persons=frozenset({"alice"}),
                location=False, unit="family",
            ),
        ),
    )
    assert policy.location_unit("signal", "r-on") == "family"
    assert policy.location_unit("signal", "r-off") is None
    assert policy.location_unit("signal", "unknown") is None


async def test_states_staleness_driving_and_multi_circle_isolation(aiohttp_client: Any) -> None:
    world = await _build_world()
    bindings: FakeBindingStore = world["bindings"]
    store: FakePresenceStore = world["presence"]
    for pid, name in (
        ("carol", "Carol"), ("dan", "Dan"), ("erin", "Erin"),
        ("frank", "Frank"), ("grace", "Grace"), ("heidi", "Heidi"),
    ):
        await _register(bindings, world["sessions"], person_id=pid, display_name=name)
        await bindings.set_membership(
            person_id=pid, scope=SCOPE_LOC, member=True, source="authored",
        )

    world["circles"]["c1"] = frozenset(
        {"alice", "bob", "carol", "dan", "erin", "frank", "grace", "heidi"},
    )
    world["circles"]["c2"] = frozenset({"alice", "heidi"})

    # alice: live + exactly at STALE_AFTER_MS -> stale=False, driving=True
    await store.record_member_state(circle_id="c1", person_id="alice", state="live", at_ms=NOW_MS)
    await store.record_fix(
        fix=_fix("alice", ts=NOW_MS - STALE_AFTER_MS, is_driving=True), unit=UNIT_A.id,
    )
    # bob: stale past STALE_AFTER_MS -> sharing, stale=True, driving=None
    await store.record_member_state(circle_id="c1", person_id="bob", state="stale", at_ms=NOW_MS)
    await store.record_fix(
        fix=_fix("bob", ts=NOW_MS - STALE_AFTER_MS - 1_000, is_driving=None), unit=UNIT_A.id,
    )
    # carol: disconnected with admitted fix -> sharing, position shown
    await store.record_member_state(
        circle_id="c1", person_id="carol", state="disconnected", at_ms=NOW_MS,
    )
    await store.record_fix(fix=_fix("carol", ts=NOW_MS - 120_000), unit=UNIT_A.id)
    # dan: no_fix -> sharing, no position
    await store.record_member_state(circle_id="c1", person_id="dan", state="no_fix", at_ms=NOW_MS)
    # erin: sharing_off WITH an old admitted fix -> not_sharing, no position
    await store.record_member_state(
        circle_id="c1", person_id="erin", state="sharing_off", at_ms=NOW_MS,
    )
    await store.record_fix(fix=_fix("erin", ts=NOW_MS - 30_000), unit=UNIT_A.id)
    # frank: unavailable -> unavailable, no position
    await store.record_member_state(
        circle_id="c1", person_id="frank", state="unavailable", at_ms=NOW_MS,
    )
    await store.record_fix(fix=_fix("frank", ts=NOW_MS - 30_000), unit=UNIT_A.id)
    # grace: no state recorded at all -> unavailable, no position
    await store.record_fix(fix=_fix("grace", ts=NOW_MS - 30_000), unit=UNIT_A.id)
    # heidi: c1 is live (older fix), c2 is sharing_off (newer fix) -> uses ONLY c1's fix
    await store.record_member_state(circle_id="c1", person_id="heidi", state="live", at_ms=NOW_MS)
    await store.record_member_state(
        circle_id="c2", person_id="heidi", state="sharing_off", at_ms=NOW_MS,
    )
    await store.record_fix(
        fix=_fix("heidi", circle_id="c1", ts=NOW_MS - 60_000, lat=22.11), unit=UNIT_A.id,
    )
    await store.record_fix(
        fix=_fix("heidi", circle_id="c2", ts=NOW_MS - 10_000, lat=22.99), unit=UNIT_A.id,
    )

    client = await aiohttp_client(world["app"])
    resp = await client.get("/v1/presence/positions", headers=HEADERS_A)
    assert resp.status == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    body = await resp.json()
    assert body["outcome"] == "ok"
    assert body["payload"]["order"] == "person_id"
    assert body["payload"]["complete"] is True
    assert body["payload"]["next_cursor"] is None

    by_id = {item["person"]["id"]: item for item in body["payload"]["items"]}
    assert list(by_id) == sorted(by_id)
    for item in by_id.values():
        assert set(item) == {
            "person", "sharing", "position", "place", "since", "since_at_least"}
        if item["position"] is not None:
            assert set(item["position"]) == {
                "coordinate", "taken_at", "age_seconds", "stale", "driving",
            }
            assert set(item["position"]["coordinate"]) == {"latitude", "longitude", "accuracy_m"}

    assert by_id["alice"]["sharing"] == "sharing"
    assert by_id["alice"]["position"]["stale"] is False
    assert by_id["alice"]["position"]["age_seconds"] == STALE_AFTER_MS // 1000
    assert by_id["alice"]["position"]["driving"] is True

    assert by_id["bob"]["sharing"] == "sharing"
    assert by_id["bob"]["position"]["stale"] is True
    assert by_id["bob"]["position"]["age_seconds"] == STALE_AFTER_MS // 1000 + 1
    assert by_id["bob"]["position"]["driving"] is None

    assert by_id["carol"]["sharing"] == "sharing"
    assert by_id["carol"]["position"]["age_seconds"] == 120
    assert by_id["dan"]["sharing"] == "sharing" and by_id["dan"]["position"] is None
    assert by_id["erin"]["sharing"] == "not_sharing" and by_id["erin"]["position"] is None
    assert by_id["frank"]["sharing"] == "unavailable" and by_id["frank"]["position"] is None
    assert by_id["grace"]["sharing"] == "unavailable" and by_id["grace"]["position"] is None
    assert by_id["heidi"]["sharing"] == "sharing"
    assert by_id["heidi"]["position"]["coordinate"]["latitude"] == 22.11


async def test_page_caps_at_max_page_limit_and_marks_incomplete(aiohttp_client: Any) -> None:
    world = await _build_world()
    bindings: FakeBindingStore = world["bindings"]
    store: FakePresenceStore = world["presence"]
    members = {"alice", "bob"}
    for i in range(MAX_PAGE_LIMIT - 1):
        pid = f"p-{i:03d}"
        members.add(pid)
        await _register(bindings, world["sessions"], person_id=pid, display_name=f"P {i}")
        await bindings.set_membership(
            person_id=pid, scope=SCOPE_LOC, member=True, source="authored",
        )
        await store.record_member_state(circle_id="c1", person_id=pid, state="no_fix", at_ms=NOW_MS)
    assert len(members) == MAX_PAGE_LIMIT + 1
    world["circles"]["c1"] = frozenset(members)

    client = await aiohttp_client(world["app"])
    resp = await client.get("/v1/presence/positions", headers=HEADERS_A)
    body = await resp.json()
    assert resp.status == 200
    assert len(body["payload"]["items"]) == MAX_PAGE_LIMIT
    assert body["payload"]["complete"] is False
    assert [i["person"]["id"] for i in body["payload"]["items"]] == sorted(members)[:MAX_PAGE_LIMIT]

    # Dropping one person down to MAX_PAGE_LIMIT makes the page complete.
    world["circles"]["c1"] = frozenset(sorted(members)[:MAX_PAGE_LIMIT])
    resp2 = await client.get("/v1/presence/positions", headers=HEADERS_A)
    body2 = await resp2.json()
    assert len(body2["payload"]["items"]) == MAX_PAGE_LIMIT
    assert body2["payload"]["complete"] is True


@pytest.mark.parametrize("drift", ["retract_view", "leave_circle", "leave_roster", "gain_person"])
async def test_access_drift_between_first_check_and_release(
    aiohttp_client: Any, drift: str,
) -> None:
    hook: list[Callable[[], Awaitable[None]]] = []

    class _HookedStore(FakePresenceStore):
        async def read_positions(
            self, targets: Any,
        ) -> dict[str, MemberPositionData]:
            data = await super().read_positions(targets)
            if hook:
                await hook.pop()()
            return data

    store = _HookedStore()
    world = await _build_world(store=store)
    bindings: FakeBindingStore = world["bindings"]
    grants: FakeGrantStore = world["grants"]
    await _register(bindings, world["sessions"], person_id="carol", display_name="Carol")
    await bindings.set_membership(
        person_id="carol", scope=SCOPE_LOC, member=True, source="authored",
    )
    for pid in ("alice", "bob", "carol"):
        await store.record_member_state(circle_id="c1", person_id=pid, state="live", at_ms=NOW_MS)
        await store.record_fix(fix=_fix(pid), unit=UNIT_A.id)

    async def _apply_drift() -> None:
        if drift == "retract_view":
            grants._statements = frozenset(
                st for st in grants._statements if st.resource != ADDR_LOC
            )
        elif drift == "leave_circle":
            world["circles"]["c1"] = frozenset({"alice"})
        elif drift == "leave_roster":
            await bindings.set_membership(
                person_id="bob", scope=SCOPE_LOC, member=False, source="authored",
            )
        elif drift == "gain_person":
            world["circles"]["c1"] = frozenset({"alice", "bob", "carol"})

    hook.append(_apply_drift)
    client = await aiohttp_client(world["app"])
    resp = await client.get("/v1/presence/positions", headers=HEADERS_A)
    body = await resp.json()

    if drift == "gain_person":
        assert resp.status == 503
        assert body["outcome"] == "unavailable"
        assert body["payload"] is None
    else:
        assert resp.status == 200
        assert body["outcome"] == "ok"
        returned = {item["person"]["id"] for item in body["payload"]["items"]}
        assert "bob" not in returned
        if drift == "retract_view":
            assert returned == set()
        else:
            assert returned == {"alice"}


async def test_source_failures_return_503_and_nothing_leaks_to_logs_metrics_or_traces(
    aiohttp_client: Any,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    planted_person = "person_planted_9914"
    planted_circle = "circle_planted_8827"
    planted_lat = 22.739182
    planted_lng = 114.628491
    fail_circles = False

    class _FailToggleStore(FakePresenceStore):
        fail = False

        async def read_positions(self, targets: Any) -> dict[str, MemberPositionData]:
            if self.fail:
                raise RuntimeError(
                    f"db boom {planted_person} {planted_circle} {planted_lat} {planted_lng}",
                )
            return await super().read_positions(targets)

    store = _FailToggleStore()

    async def _circles() -> Mapping[str, frozenset[str]]:
        if fail_circles:
            raise CircleUnavailableError(
                f"circle boom {planted_circle} {planted_person}",
            )
        return {planted_circle: frozenset({"alice", planted_person})}

    metrics = Metrics()
    try:
        world = await _build_world(circles_fn=_circles, store=store, metrics=metrics)
        await _register(
            world["bindings"], world["sessions"], person_id=planted_person, display_name="Planted",
        )
        await world["bindings"].set_membership(
            person_id=planted_person, scope=SCOPE_LOC, member=True, source="authored",
        )
        await store.record_member_state(
            circle_id=planted_circle, person_id=planted_person, state="live", at_ms=NOW_MS,
        )
        await store.record_fix(
            fix=_fix(
                planted_person, circle_id=planted_circle, lat=planted_lat, lng=planted_lng,
            ),
            unit=UNIT_A.id,
        )
        client = await aiohttp_client(world["app"])

        with caplog.at_level(logging.DEBUG):
            ok_resp = await client.get("/v1/presence/positions", headers=HEADERS_A)
            assert ok_resp.status == 200
            assert ok_resp.headers.get("Cache-Control") == "no-store"
            ok_items = {i["person"]["id"]: i for i in (await ok_resp.json())["payload"]["items"]}
            assert ok_items[planted_person]["position"]["coordinate"]["latitude"] == planted_lat

            fail_circles = True
            r_circle = await client.get("/v1/presence/positions", headers=HEADERS_A)
            assert r_circle.status == 503
            assert (await r_circle.json())["outcome"] == "unavailable"
            fail_circles = False

            store.fail = True
            r_db = await client.get("/v1/presence/positions", headers=HEADERS_A)
            assert r_db.status == 503
            assert (await r_db.json())["outcome"] == "unavailable"

        rendered_metrics = metrics.render()
        assert "nora_api_reads_total" in rendered_metrics
        spans = exporter.get_finished_spans()
        assert spans, "positive control: tracing recorded spans"
        for needle in (planted_person, planted_circle, str(planted_lat), str(planted_lng)):
            assert needle not in caplog.text
            assert needle not in rendered_metrics
            for sp in spans:
                assert needle not in sp.name
                for k, v in (sp.attributes or {}).items():
                    assert needle not in str(k) and needle not in str(v)
                for ev in sp.events:
                    assert needle not in ev.name
                    for k, v in (ev.attributes or {}).items():
                        assert needle not in str(k) and needle not in str(v)
    finally:
        provider.shutdown()


async def test_current_circles_rechecks_canonical_identity_on_concurrent_consolidation() -> None:
    class _StaticObs:
        def __init__(self, rows: tuple[CircleObservation, ...]) -> None:
            self._rows = rows

        async def read(self) -> tuple[CircleObservation, ...]:
            return self._rows

    class _MergingBindings(FakeBindingStore):
        def __init__(self) -> None:
            super().__init__()
            self.merges: list[tuple[str, str]] = []

        async def standings_of(self, person_ids: Collection[str]) -> dict[str, PersonStanding]:
            read = await super().standings_of(person_ids)
            if self.merges and self.merges[0][0] in person_ids:  # right after it was read
                former, survivor = self.merges.pop(0)
                await self.consolidate(survivor=survivor, former=former)
            return read

    bindings = _MergingBindings()
    registry = FakeIdentityRegistry()
    for pid, member in (("former-1", "m-1"), ("survivor-1", None), ("p-a", "m-2"), ("p-b", None),
                        ("p-c", None)):
        ident = (
            Identifier("life360", "member_id", member)
            if member is not None else Identifier("signal", "uuid", f"sig-{pid}")
        )
        await bindings.register(
            person=ManagedPerson(pid, PersonLifecycle.ACTIVE, display_name=pid),
            account=ManagedAccount(
                f"acct-{pid}", pid, ident.platform, frozenset({ident}), AccountState.BOUND,
            ),
        )
        await registry.ensure_identity(external_id=pid, traits={"display_name": pid})

    # Single merge mid-resolution: restarts once and returns survivor, never merged-away former.
    bindings.merges = [("former-1", "survivor-1")]
    accounts = ManagedPresenceAccounts(
        bindings, registry, _StaticObs((CircleObservation("c1", NOW_MS, ("m-1",)),)),
    )
    resolved = await accounts.current_circles()
    assert resolved == {"c1": frozenset({"survivor-1"})}

    # Repeated merge across both attempts: raises so the API fails closed as 503.
    bindings.merges = [("p-a", "p-b"), ("p-b", "p-c")]
    unstable = ManagedPresenceAccounts(
        bindings, registry, _StaticObs((CircleObservation("c1", NOW_MS, ("m-2",)),)),
    )
    with pytest.raises(RuntimeError, match="changed"):
        await unstable.current_circles()


async def test_authority_binding_failure_does_not_log_planted_person_id(
    aiohttp_client: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    planted_viewer = "viewer_planted_sql_7731"
    token = "synthetic-g6-viewer-token"  # noqa: S105 — synthetic test fixture

    class _FailingAuthorityBindings(FakeBindingStore):
        def __init__(self) -> None:
            super().__init__()
            self._checks = 0

        async def identity_held(self, person_id: str) -> bool:
            if person_id == planted_viewer:
                self._checks += 1
                if self._checks >= 2:
                    raise RuntimeError(
                        f"DBAPIError params={{'person_id_1': '{planted_viewer}'}}",
                    )
            return await super().identity_held(person_id)

    bindings = _FailingAuthorityBindings()
    sessions = FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = FakeGrantStore()
    topology = FakeTopologySource(
        rooms={SCOPE_LOC.id: (UNIT_A.id, False)},
        units={UNIT_A.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    await _register(
        bindings, sessions, person_id=planted_viewer, display_name="Planted", token=token,
    )
    routes = public_routes(
        bindings=bindings,
        sessions=sessions,
        topology=topology,
        authority=authority,
        presence=FakePresenceStore(),
        presence_circles=lambda: _async_return({"c1": frozenset({planted_viewer})}),
        own_clearances=own_pages(
            bindings, authority, topology,
            circles=lambda: _async_return({"c1": frozenset({planted_viewer})}),
            rooms=lambda: [(ROOM_LOC, UNIT_A.id, True)]),
    )
    app = build_public_door(routes=routes, metrics=Metrics(), bindings=bindings, sessions=sessions)
    client = await aiohttp_client(app)

    with caplog.at_level(logging.DEBUG):
        resp = await client.get(
            "/v1/presence/positions", headers={"Authorization": f"Bearer {token}"},
        )
        body = await resp.json()

    assert resp.status == 503
    assert body["outcome"] == "unavailable"
    assert "authority check failed" in caplog.text
    assert planted_viewer not in caplog.text
