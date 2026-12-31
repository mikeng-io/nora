"""Integration tests: real Postgres `PresenceStore`, `HttpCircleObservations`, and pinned
Ory Keto/Kratos serving `presence` `positions` on Nora's public v1 API door."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.own_pages import OwnPages
from nora.agent.whereis import STALE_AFTER_MS
from nora.app.api import build_public_door, public_routes
from nora.config.identity import ManagedOryConfig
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
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry
from nora.domain.management import Scope, ScopeKind
from nora.domain.presence import MemberPositionData, WireState
from nora.domain.resource_registry import Conversation
from nora.infra.presence_circles import HttpCircleObservations
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocation_schema import GRAPH_RESTORE_REVOCATION
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import PRESENCE_FIXES
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import (
    AuthorityService,
    ManagedPresenceAccounts,
    StatementRecord,
    managed_services,
)
from nora.policy import Policy
from nora.testing.session_authority import FakeSessionAuthority
from tests.integration.managed_ory import _docker, ory_stack

pytestmark = pytest.mark.integration

UNIT_A = Scope(ScopeKind.UNIT, "family")
UNIT_OTHER = Scope(ScopeKind.UNIT, "other")
ROOM_LOC = ("signal", "room-loc")
ROOM_OFF = ("signal", "room-off")
ROOM_DENIED = ("signal", "room-denied")
ROOM_OPEN = ("signal", "room-open")
SCOPE_LOC = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_LOC))
SCOPE_OFF = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OFF))
SCOPE_DENIED = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_DENIED))
SCOPE_OPEN = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OPEN))
ADDR_LOC = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-loc")
ADDR_OFF = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-off")
ADDR_DENIED = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-denied")
ADDR_OPEN = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-open")

CIRCLE_SHARED = "circle_ory_planted_517"
CIRCLE_OTHER = "circle_ory_unshared_999"
DIR_KEY = "synthetic-presence-dir-key"
TOKEN_A = "synthetic-ory-pos-token-a"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
PLANTED_LAT = 22.841923
PLANTED_LNG = 114.519284


class _HookedPresenceStore(PresenceStore):
    def __init__(self, engine: Any) -> None:
        super().__init__(engine)
        self.before_release: Callable[[], Awaitable[None]] | None = None
        self.fail = False

    async def read_positions(self, targets: Any) -> dict[str, MemberPositionData]:
        if self.fail:
            raise RuntimeError("synthetic presence store outage")
        data = await super().read_positions(targets)
        if self.before_release is not None:
            hook = self.before_release
            self.before_release = None
            await hook()
        return data


async def _insert_fix(
    engine: Any,
    *,
    circle_id: str,
    person_id: str,
    unit: str | None,
    ts: int,
    lat: float,
    lng: float,
    accuracy_m: float | None = 12.0,
    wire_state: WireState = WireState.LIVE,
    is_driving: bool | None = False,
) -> int:
    async with engine.begin() as conn:
        row_id = await conn.scalar(
            sa.insert(PRESENCE_FIXES)
            .values(
                circle_id=circle_id,
                person_id=person_id,
                unit=unit,
                ts=ts,
                lat=lat,
                lng=lng,
                accuracy_m=accuracy_m,
                is_driving=None if is_driving is None else int(is_driving),
                battery=85.0,
                address="Hidden Street",
                speed_kmh=30.0,
                wire_state=wire_state.value,
                recorded_at=ts,
            )
            .returning(PRESENCE_FIXES.c.id)
        )
    assert row_id is not None
    return int(row_id)


async def _register_person(
    bindings: BindingStore,
    kratos: IdentityRegistry,
    sessions: FakeSessionAuthority,
    *,
    person_id: str,
    display_name: str,
    life360_member: str | None,
    token: str | None = None,
) -> None:
    ident = (
        Identifier("life360", "member_id", life360_member)
        if life360_member is not None
        else Identifier("signal", "uuid", f"sig-{person_id}")
    )
    out = await bindings.register(
        person=ManagedPerson(
            person_id=person_id, lifecycle=PersonLifecycle.ACTIVE, display_name=display_name,
        ),
        account=ManagedAccount(
            account_id=str(uuid4()),
            person_id=person_id,
            platform=ident.platform,
            identifiers=frozenset({ident}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE
    k_out, remote_id = await kratos.ensure_identity(
        external_id=person_id,
    )
    assert k_out.status is OutcomeStatus.COMPLETE and remote_id
    assert (await bindings.correlate_kratos(
        person_id=person_id, kratos_identity_id=remote_id,
    )).status is OutcomeStatus.COMPLETE
    if token is not None:
        now = datetime.now(UTC)
        sessions.mint(
            token,
            PersonSession(
                session_id=f"sess-{person_id}",
                external_id=person_id,
                authenticated_at=now,
                expires_at=now + timedelta(hours=24),
                methods=("code",),
            ),
        )


def _directory_app(state: dict[str, Any]) -> web.Application:
    app = web.Application()

    async def _memberships(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {DIR_KEY}":
            return web.Response(status=401)
        if state["fail"]:
            return web.Response(status=503)
        return web.json_response({
            "circles": [
                {
                    "circle_id": CIRCLE_SHARED,
                    "observed_ms": state["observed_ms"],
                    "member_ids": list(state["members"]),
                },
            ],
        })

    app.router.add_get("/memberships", _memberships)
    return app


async def _seed_identities_and_rooms(
    bindings: BindingStore,
    kratos: IdentityRegistry,
    sessions: FakeSessionAuthority,
    statements: StatementRecord,
    authority: AuthorityService,
) -> None:
    people = [
        ("person_a_viewer", "Viewer A", "l360-a", TOKEN_A),
        ("person_b_planted_404", "Person B", "l360-b", None),
        ("person_c_loc_off", "Person C", "l360-c", None),
        ("person_d_no_circle", "Person D", None, None),
        ("person_e_no_view", "Person E", "l360-e", None),
        ("person_f_open_room", "Person F", "l360-f", None),
        ("person_g_sharing_off", "Person G", "l360-g", None),
        ("person_h_unavail", "Person H", "l360-h", None),
        ("person_i_former_surv", "Person I", "l360-i", None),
    ]
    for pid, name, member, tok in people:
        await _register_person(
            bindings, kratos, sessions,
            person_id=pid, display_name=name, life360_member=member, token=tok,
        )
    # Former identity consolidated into person_i_former_surv.
    await _register_person(
        bindings, kratos, sessions,
        person_id="person_i_retired", display_name="Old I", life360_member=None,
    )
    assert (await bindings.consolidate(
        survivor="person_i_former_surv", former="person_i_retired",
    )).status is OutcomeStatus.COMPLETE

    # ROOM_LOC (location=True, A may view): A, B, D, G, H, I
    for pid in (
        "person_a_viewer", "person_b_planted_404", "person_d_no_circle",
        "person_g_sharing_off", "person_h_unavail", "person_i_former_surv",
    ):
        await bindings.set_membership(person_id=pid, scope=SCOPE_LOC, member=True, source="seed")
    # ROOM_OFF (location=False, A may view): A, C
    for pid in ("person_a_viewer", "person_c_loc_off"):
        await bindings.set_membership(person_id=pid, scope=SCOPE_OFF, member=True, source="seed")
    # ROOM_DENIED (location=True, A may NOT view): A, E
    for pid in ("person_a_viewer", "person_e_no_view"):
        await bindings.set_membership(person_id=pid, scope=SCOPE_DENIED, member=True, source="seed")
    # ROOM_OPEN (location=True, ANYONE may view): A, F
    for pid in ("person_a_viewer", "person_f_open_room"):
        await bindings.set_membership(person_id=pid, scope=SCOPE_OPEN, member=True, source="seed")

    out = await statements.change(
        add=(
            Statement(Identity("person_a_viewer"), Action.VIEW, ADDR_LOC, Effect.ALLOW, authored()),
            Statement(Identity("person_a_viewer"), Action.VIEW, ADDR_OFF, Effect.ALLOW, authored()),
            Statement(Identity("person_c_loc_off"), Action.VIEW, ADDR_OFF, Effect.ALLOW,
                      authored()),
            Statement(Identity("person_e_no_view"), Action.VIEW, ADDR_DENIED, Effect.ALLOW,
                      authored()),
            *(Statement(Identity(who), Action.VIEW, ADDR_LOC, Effect.ALLOW, authored()) for who in (
                "person_b_planted_404", "person_d_no_circle", "person_g_sharing_off",
                "person_h_unavail", "person_i_former_surv")),
            Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
        ),
        operation_id="op-seed-presence-ory",
    )
    assert out.status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE


async def _seed_presence_rows(engine: Any, store: _HookedPresenceStore) -> int:
    now_ms = int(time.time() * 1000)
    # Viewer A: live fresh fix
    await store.record_member_state(
        circle_id=CIRCLE_SHARED, person_id="person_a_viewer", state="live", at_ms=now_ms,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_a_viewer",
        unit=UNIT_A.id, ts=now_ms - 30_000, lat=22.30, lng=114.17, is_driving=False,
    )

    # Person B: older admitted stale fix + newer rough, non-live, hidden, wrong-unit,
    # null-unit, and unshared-circle fixes that must all be skipped.
    b_admitted_ts = now_ms - STALE_AFTER_MS - 120_000
    await store.record_member_state(
        circle_id=CIRCLE_SHARED, person_id="person_b_planted_404", state="live", at_ms=now_ms,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_b_planted_404",
        unit=UNIT_A.id, ts=b_admitted_ts, lat=PLANTED_LAT, lng=PLANTED_LNG,
        accuracy_m=25.0, is_driving=True,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_b_planted_404",
        unit=UNIT_A.id, ts=now_ms - 5_000, lat=22.91, lng=114.91, accuracy_m=250.0,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_b_planted_404",
        unit=UNIT_A.id, ts=now_ms - 4_000, lat=22.92, lng=114.92,
        wire_state=WireState.STALE,
    )
    hidden_id = await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_b_planted_404",
        unit=UNIT_A.id, ts=now_ms - 3_000, lat=22.93, lng=114.93,
    )
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(GRAPH_RESTORE_REVOCATION).values(
                unit=UNIT_A.id, key_kind="presence_fixes", key_value=str(hidden_id),
            )
        )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_b_planted_404",
        unit=UNIT_OTHER.id, ts=now_ms - 2_000, lat=22.94, lng=114.94,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_b_planted_404",
        unit=None, ts=now_ms - 1_500, lat=22.95, lng=114.95,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_OTHER, person_id="person_b_planted_404",
        unit=UNIT_A.id, ts=now_ms - 1_000, lat=22.96, lng=114.96,
    )

    # Person G: sharing_off with an old admitted fix -> not_sharing, no position
    await store.record_member_state(
        circle_id=CIRCLE_SHARED, person_id="person_g_sharing_off",
        state="sharing_off", at_ms=now_ms,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_g_sharing_off",
        unit=UNIT_A.id, ts=now_ms - 60_000, lat=22.40, lng=114.20,
    )
    # Person H: unavailable state -> unavailable, no position
    await store.record_member_state(
        circle_id=CIRCLE_SHARED, person_id="person_h_unavail",
        state="unavailable", at_ms=now_ms,
    )
    # Person I: live fix stored under former retired id
    await store.record_member_state(
        circle_id=CIRCLE_SHARED, person_id="person_i_retired", state="live", at_ms=now_ms,
    )
    await _insert_fix(
        engine, circle_id=CIRCLE_SHARED, person_id="person_i_retired",
        unit=UNIT_A.id, ts=now_ms - 60_000, lat=22.55, lng=114.15,
    )
    return now_ms


async def _assert_drift_and_outages(
    http: aiohttp.ClientSession,
    base: str,
    *,
    bindings: BindingStore,
    statements: StatementRecord,
    authority: AuthorityService,
    store: _HookedPresenceStore,
    dir_state: dict[str, Any],
    keto_container: str,
    now_ms: int,
) -> None:
    # 1. Read waits for no writer: hold bindings.mutation() while GET completes.
    lock_held, release_lock = asyncio.Event(), asyncio.Event()

    async def _hold_writer() -> None:
        async with bindings.mutation():
            lock_held.set()
            await release_lock.wait()

    writer_task = asyncio.create_task(_hold_writer())
    try:
        await asyncio.wait_for(lock_held.wait(), timeout=5)
        async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_conc:
            assert r_conc.status == 200
            assert (await r_conc.json())["outcome"] == "ok"
    finally:
        release_lock.set()
        await asyncio.wait_for(writer_task, timeout=5)

    # 2. Access lost mid-read: B leaves circle observation -> B omitted.
    async def _drop_b_circle() -> None:
        dir_state["members"] = [m for m in dir_state["members"] if m != "l360-b"]

    store.before_release = _drop_b_circle
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_drop_c:
        assert r_drop_c.status == 200
        ids = {i["person"]["id"] for i in (await r_drop_c.json())["payload"]["items"]}
        assert "person_b_planted_404" not in ids and "person_a_viewer" in ids

    # 3. Access gained mid-read: B rejoins circle observation -> 503.
    async def _readd_b_circle() -> None:
        dir_state["members"].append("l360-b")

    store.before_release = _readd_b_circle
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_gain:
        assert r_gain.status == 503
        assert (await r_gain.json())["outcome"] == "unavailable"

    # 4. Access lost mid-read: B leaves room roster -> B omitted.
    async def _drop_b_roster() -> None:
        await bindings.set_membership(
            person_id="person_b_planted_404", scope=SCOPE_LOC, member=False, source="seed",
        )

    store.before_release = _drop_b_roster
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_drop_r:
        assert r_drop_r.status == 200
        ids = {i["person"]["id"] for i in (await r_drop_r.json())["payload"]["items"]}
        assert "person_b_planted_404" not in ids

    # Restore B to roster, then retract ROOM_LOC view statement mid-read -> only their own.
    await bindings.set_membership(
        person_id="person_b_planted_404", scope=SCOPE_LOC, member=True, source="seed",
    )

    stmt = Statement(Identity("person_a_viewer"), Action.VIEW, ADDR_LOC, Effect.ALLOW, authored())

    async def _retract_view() -> None:
        assert (await statements.change(
            release=(stmt,), operation_id="op-retract-loc-view",
        )).status is OutcomeStatus.COMPLETE
        assert (await authority.publish()).status is OutcomeStatus.COMPLETE

    store.before_release = _retract_view
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_retract:
        assert r_retract.status == 200
        ids = [i["person"]["id"] for i in (await r_retract.json())["payload"]["items"]]
        assert ids == ["person_a_viewer"]

    # 5. Sources down give 503, never an empty list, to a viewer of a room that has location on:
    assert (await statements.change(
        add=(stmt,), operation_id="op-give-loc-view")).status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    # 5a. Circle directory 503
    dir_state["fail"] = True
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_dir_503:
        assert r_dir_503.status == 503
        assert (await r_dir_503.json())["outcome"] == "unavailable"
    dir_state["fail"] = False

    # 5b. Circle directory stale beyond TTL
    dir_state["observed_ms"] = now_ms - 600_000
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_stale_dir:
        assert r_stale_dir.status == 503
        assert (await r_stale_dir.json())["outcome"] == "unavailable"
    dir_state["observed_ms"] = int(time.time() * 1000)

    # 5c. Database failing
    store.fail = True
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_db_fail:
        assert r_db_fail.status == 503
        assert (await r_db_fail.json())["outcome"] == "unavailable"
    store.fail = False

    # 5d. Keto stopped: nobody asks it
    _docker("stop", keto_container)
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_keto_down:
        assert r_keto_down.status == 200

    # 5e. The access statements unread
    async with bindings._engine.begin() as conn:
        await conn.execute(sa.text("ALTER TABLE access_statement RENAME TO access_statement_away"))
    async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as r_unread:
        assert r_unread.status == 503
        body_503 = await r_unread.json()
        assert body_503["outcome"] == "unavailable"
        assert body_503["payload"] is None


async def _assert_initial_read_and_leaks(
    http: aiohttp.ClientSession,
    base: str,
    *,
    caplog: pytest.LogCaptureFixture,
    metrics: Metrics,
    exporter: InMemorySpanExporter,
) -> None:
    with caplog.at_level(logging.DEBUG):
        async with http.get(f"{base}/v1/presence/positions", headers=HEADERS_A) as resp:
            assert resp.status == 200
            assert resp.headers.get("Cache-Control") == "no-store"
            body = await resp.json()

    by_id = {item["person"]["id"]: item for item in body["payload"]["items"]}
    assert set(by_id) == {
        "person_a_viewer",
        "person_b_planted_404",
        "person_g_sharing_off",
        "person_h_unavail",
        "person_i_former_surv",
    }
    for excluded in (
        "person_c_loc_off",
        "person_d_no_circle",
        "person_e_no_view",
        "person_f_open_room",
    ):
        assert excluded not in by_id

    b_pos = by_id["person_b_planted_404"]["position"]
    assert b_pos["coordinate"]["latitude"] == PLANTED_LAT
    assert b_pos["coordinate"]["longitude"] == PLANTED_LNG
    assert b_pos["stale"] is True
    assert b_pos["age_seconds"] >= STALE_AFTER_MS // 1000 + 110
    assert b_pos["driving"] is True

    assert by_id["person_g_sharing_off"]["sharing"] == "not_sharing"
    assert by_id["person_g_sharing_off"]["position"] is None
    assert by_id["person_h_unavail"]["sharing"] == "unavailable"
    assert by_id["person_h_unavail"]["position"] is None

    person_i = by_id["person_i_former_surv"]
    assert person_i["sharing"] == "sharing"
    assert person_i["position"]["coordinate"]["latitude"] == 22.55

    for needle in ("person_b_planted_404", CIRCLE_SHARED, str(PLANTED_LAT), str(PLANTED_LNG)):
        assert needle not in caplog.text
        assert needle not in metrics.render()
        for sp in exporter.get_finished_spans():
            assert needle not in sp.name
            for k, v in (sp.attributes or {}).items():
                assert needle not in str(k) and needle not in str(v)


def _test_policy() -> Policy:
    return Policy(
        conversations=(
            Conversation(
                platform="signal", ids=frozenset({ROOM_LOC[1]}), persons=None,
                primary_id=ROOM_LOC[1],
                location=True, unit=UNIT_A.id,
            ),
            Conversation(
                platform="signal", ids=frozenset({ROOM_OFF[1]}), persons=None,
                primary_id=ROOM_OFF[1],
                location=False, unit=UNIT_A.id,
            ),
            Conversation(
                platform="signal", ids=frozenset({ROOM_DENIED[1]}), persons=None,
                primary_id=ROOM_DENIED[1],
                location=True, unit=UNIT_A.id,
            ),
            Conversation(
                platform="signal", ids=frozenset({ROOM_OPEN[1]}), persons=None,
                primary_id=ROOM_OPEN[1],
                location=True, unit=UNIT_A.id,
            ),
        ),
    )


async def test_presence_positions_rule_admission_drift_lock_free_and_outages(
    clean_pg_url: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    asked_of, asked = aiohttp.TraceConfig(), list[str]()

    async def _asked(_session: Any, _context: Any, params: aiohttp.TraceRequestStartParams) -> None:
        asked.append(str(params.url))

    asked_of.on_request_start.append(_asked)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)

    try:
        with ory_stack() as stack:
            store = _HookedPresenceStore(engine)
            sessions = FakeSessionAuthority()
            policy = _test_policy()
            dir_state: dict[str, Any] = {
                "fail": False,
                "observed_ms": int(time.time() * 1000),
                "members": [
                    "l360-a", "l360-b", "l360-c", "l360-e", "l360-f",
                    "l360-g", "l360-h", "l360-i",
                ],
            }
            async with (
                TestServer(_directory_app(dir_state)) as dir_server,
                aiohttp.ClientSession(trace_configs=[asked_of]) as http,
            ):
                observations = HttpCircleObservations(
                    base_url=str(dir_server.make_url("/")),
                    key=DIR_KEY,
                    circles=(CIRCLE_SHARED,),
                    ttl_ms=120_000,
                )
                managed = ManagedOryConfig(
                    kratos_admin_url=stack.kratos_admin,
                    kratos_public_url=stack.kratos_public,
                    keto_read_url=stack.keto_read,
                    keto_write_url=stack.keto_write,
                )
                services = managed_services(
                    managed=managed,
                    session=http,
                    policy=policy,
                    engine=engine,
                    credentials={},
                    circle_observations=observations,
                )
                await _seed_identities_and_rooms(
                    services.bindings, services.registry, sessions,
                    services.statements, services.authority,
                )
                now_ms = await _seed_presence_rows(engine, store)
                presence_accounts = ManagedPresenceAccounts(
                    services.bindings, observations,
                )
                access = IdentityAccess(
                    bindings=services.bindings, authority=services.authority,
                    topology=services.topology,
                    presence_accounts=presence_accounts)
                metrics = Metrics()
                door = build_public_door(
                    routes=public_routes(
                        bindings=services.bindings,
                        sessions=sessions,
                        topology=services.topology,
                        authority=services.authority,
                        presence=store,
                        presence_circles=presence_accounts.current_circles,
                        own_clearances=OwnPages(
                            access, LineagePolicy.from_policy(policy, access=access)),
                    ),
                    metrics=metrics,
                    bindings=services.bindings,
                    sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    asked.clear()
                    await _assert_initial_read_and_leaks(
                        http, base, caplog=caplog, metrics=metrics, exporter=exporter,
                    )
                    # Who may be served is Nora's own record, for the caller and everybody shown.
                    assert not [url for url in asked if url.startswith(stack.kratos_admin)]
                    await _assert_drift_and_outages(
                        http, base,
                        bindings=services.bindings, statements=services.statements,
                        authority=services.authority, store=store, dir_state=dir_state,
                        keto_container=stack.containers[0], now_ms=now_ms,
                    )
                finally:
                    await runner.cleanup()
    finally:
        provider.shutdown()
        await engine.dispose()
