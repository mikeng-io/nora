"""Integration tests: real Postgres `SqlSubjectClaims` and pinned Ory Keto v26.2.0
serving `graph` `claims` reads on Nora's public v1 API door."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard, scan_reply
from nora.agent.lineage import LineagePolicy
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
from nora.domain.authentication import PersonSession
from nora.domain.identity import Identifier, room_handle
from nora.domain.lineage import (
    PORTAL,
    PRESENCE,
    ROW,
    Lineage,
    LineageEntry,
    RoomFacts,
    unresolved,
)
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.ory.keto import KetoClient
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.memory import wire as memory_wire
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, KetoGrantStore
from nora.testing.managed import FakeIdentityRegistry, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from tests.fakes import nobody_is_linked
from tests.integration.managed_ory import _docker, ory_stack

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
EXPIRES = NOW + timedelta(hours=24)
CANARY = "CANARY_ORY_CLAIMS_5512"
BOB_DM_PHRASE = "bob_direct_note_88412"

UNIT_FAMILY = Scope(ScopeKind.UNIT, "family")
UNIT_OTHER = Scope(ScopeKind.UNIT, "other-unit")
ROOM_GROUP = ("signal", "room-group")
ROOM_OPEN = ("signal", "room-open")
ROOM_OTHER = ("signal", "room-other")
DM_ALICE = str(uuid5(NAMESPACE_DNS, "claims.api.direct.alice"))
DM_BOB = str(uuid5(NAMESPACE_DNS, "claims.api.direct.bob"))
ROOM_UNSHARED = str(uuid5(NAMESPACE_DNS, "claims.api.unshared"))

SCOPE_GROUP = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_GROUP))
SCOPE_OPEN = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OPEN))
SCOPE_OTHER = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OTHER))
ADDR_FAMILY = ResourceAddress(ResourceKind.UNIT, "family")
ADDR_GROUP = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-group")
ADDR_OPEN = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-open")
ADDR_OTHER = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-other")

TOKEN_A = "synthetic-keto-claims-token-a"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-keto-claims-token-b"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}


def _strip_volatile(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in {"when", "trace"}}


def _screen() -> Any:
    guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), CANARY)

    def _check(text: str) -> str | None:
        return scan_reply(text, content_checks=False) or guard.check(text)

    return _check


async def _register(
    bindings: SqlBindingStore,
    sessions: FakeSessionAuthority | None,
    *,
    person_id: str,
    display_name: str,
    signal_uuid: str,
    token: str | None = None,
    lifecycle: PersonLifecycle = PersonLifecycle.ACTIVE,
) -> None:
    out = await bindings.register(
        person=ManagedPerson(
            person_id=person_id,
            lifecycle=lifecycle,
            display_name=display_name,
        ),
        account=ManagedAccount(
            account_id=str(uuid4()),
            person_id=person_id,
            platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", signal_uuid)}),
            state=AccountState.BOUND,
        ),
    )
    assert out.status is OutcomeStatus.COMPLETE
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


async def _seed_message(
    engine: AsyncEngine,
    *,
    graph_id: str,
    unit: str,
    room: str,
    dm: bool,
    person: str,
    body: str,
    at: datetime = NOW,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=unit, kind="item"))
        await conn.execute(sa.insert(MESSAGES).values(
            graph_id=graph_id,
            unit=unit,
            platform="signal",
            conversation_id=room,
            conversation_type="dm" if dm else "group",
            origin_room=room,
            sender_id=str(uuid5(NAMESPACE_DNS, graph_id)),
            ts=int(at.timestamp() * 1000),
            created_at=at.isoformat(),
            occurred_at=at,
            asserted_at=at,
            valid_from=at,
            person_id=person,
            identities=[person],
            body=body,
            exposure="external",
        ))


async def _seed_claim(
    graph: SqlCognitiveGraph,
    *,
    graph_id: str,
    unit: str = UNIT_FAMILY.id,
    identities: list[str] | None = None,
    origin_room: str | None = f"signal:{ROOM_GROUP[1]}",
    text: str = "Generated claim",
    part: str = "fact",
    state: str = "live",
    exposure: str = "external",
    asserted_at: datetime = NOW,
    **extra: Any,
) -> None:
    await graph.create(CLAIM, {
        "id": graph_id,
        "unit": unit,
        "kind": "claim",
        "basis": "inferred",
        "part": part,
        "reasoning": "told",
        "confidence": "high",
        "state": state,
        "exposure": exposure,
        "writer": "fixture",
        "origin_room": origin_room,
        "identities": identities if identities is not None else ["alice"],
        "asserted_at": asserted_at,
        "content": {"text": text},
        **extra,
    })


async def _seed_edge(
    engine: AsyncEngine, *, src: str, dst: str, edge_type: str, unit: str = UNIT_FAMILY.id,
) -> None:
    edge_id = f"edge-{src}-{edge_type}-{dst}"
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=edge_id, unit=unit, kind="edge"))
        await conn.execute(sa.insert(EDGE).values(
            id=edge_id,
            unit=unit,
            kind="edge",
            basis="computed",
            state="live",
            exposure="external",
            writer="fixture",
            asserted_at=NOW,
            src_id=src,
            dst_id=dst,
            type=edge_type,
        ))


class _RevokeOnSecondAskKeto(KetoGrantStore):
    """Revokes Alice's group room in real Keto on the second ask of one request."""

    def __init__(self, client: KetoClient, statements: SqlStatementRecord) -> None:
        super().__init__(client)
        self._statements = statements
        self._authority: AuthorityService | None = None
        self.arm = False
        self.calls = 0

    def bind(self, authority: AuthorityService) -> None:
        self._authority = authority

    async def ask(self, questions: Any, registry: Any) -> Any:
        if self.arm:
            self.calls += 1
            if self.calls == 2 and self._authority is not None:
                self.arm = False
                out = await self._statements.change(
                    release=(
                        Statement(Identity("alice"), Action.VIEW, ADDR_GROUP, Effect.ALLOW,
                                  authored()),
                    ),
                    operation_id=f"op-revoke-{uuid4().hex[:8]}",
                )
                assert out.status is OutcomeStatus.COMPLETE
                assert (await self._authority.publish()).status is OutcomeStatus.COMPLETE
        return await super().ask(questions, registry)


class _FailingDirectHolderAccess(IdentityAccess):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.fail_direct = False

    async def direct_holder(self, platform: str, address: str) -> str | None:
        if self.fail_direct:
            raise TimeoutError("direct holder lookup timed out")
        return await super().direct_holder(platform, address)


async def _seed_graph_fixture(engine: AsyncEngine) -> None:
    graph = SqlCognitiveGraph(engine)
    t_base = NOW - timedelta(minutes=10)
    await _seed_message(
        engine, graph_id="msg-group-bob", unit=UNIT_FAMILY.id, room=ROOM_GROUP[1],
        dm=False, person="bob", body="Alice bikes to work", at=t_base,
    )
    lat_deg = 123456 / 10_000
    lng_deg = 789012 / 10_000
    coord = f"{lat_deg:.4f}, {lng_deg:.4f}"
    await _seed_message(
        engine, graph_id="msg-group-coord", unit=UNIT_FAMILY.id, room=ROOM_GROUP[1],
        dm=False, person="bob", body=f"Meet at {coord}", at=t_base,
    )
    await _seed_message(
        engine, graph_id="msg-open-carol", unit=UNIT_FAMILY.id, room=ROOM_OPEN[1],
        dm=False, person="carol", body="Open room hello", at=t_base,
    )
    await _seed_message(
        engine, graph_id="msg-group-carol", unit=UNIT_FAMILY.id, room=ROOM_GROUP[1],
        dm=False, person="carol", body="Group hello", at=t_base,
    )
    await _seed_message(
        engine, graph_id="msg-dm-alice", unit=UNIT_FAMILY.id, room=DM_ALICE,
        dm=True, person="alice", body="My private DM note", at=t_base,
    )
    await _seed_message(
        engine, graph_id="msg-dm-bob", unit=UNIT_FAMILY.id, room=DM_BOB,
        dm=True, person="bob", body=f"Private {BOB_DM_PHRASE}", at=t_base,
    )

    # Claims about Alice in family:
    await _seed_claim(
        graph, graph_id="claim-group", text="Bikes to work",
        origin_room=f"signal:{ROOM_GROUP[1]}", asserted_at=t_base + timedelta(seconds=5),
    )
    await _seed_edge(engine, src="claim-group", dst="msg-group-bob", edge_type="cites")
    await _seed_edge(engine, src="claim-group", dst="msg-dm-bob", edge_type="cites")

    await _seed_claim(
        graph, graph_id="claim-own-dm", text="Prefers tea in the morning",
        origin_room=f"{PORTAL}:alice", asserted_at=t_base + timedelta(seconds=5),
    )
    await _seed_edge(engine, src="claim-own-dm", dst="msg-dm-alice", edge_type="cites")

    await _seed_claim(
        graph, graph_id="claim-other-dm", text=f"Private from Bob: {BOB_DM_PHRASE}",
        origin_room=f"{PORTAL}:bob", asserted_at=t_base + timedelta(seconds=4),
    )
    await _seed_claim(
        graph, graph_id="claim-lineage-other-dm", text=f"Derived from {BOB_DM_PHRASE}",
        origin_room=f"signal:{ROOM_GROUP[1]}",
        lineage=Lineage.of({ROW: (unresolved(f"{PORTAL}:bob"),)}).to_json(),
        asserted_at=t_base + timedelta(seconds=4),
    )
    await _seed_claim(
        graph, graph_id="claim-hidden", text="Disputed by Alice",
        origin_room=f"signal:{ROOM_GROUP[1]}", state="hidden",
        asserted_at=t_base + timedelta(seconds=4),
    )
    await _seed_claim(
        graph, graph_id="claim-unshared", text="From unshared room",
        origin_room=f"signal:{ROOM_UNSHARED}", asserted_at=t_base + timedelta(seconds=4),
    )
    await _seed_claim(
        graph, graph_id="claim-location", text="Often near Central", exposure="location",
        lineage=Lineage.of({ROW: (LineageEntry(PRESENCE, "bob"),)}).to_json(),
        asserted_at=t_base + timedelta(seconds=4),
    )
    await _seed_claim(
        graph, graph_id="claim-coord", text=f"Coffee near {coord}",
        origin_room=f"signal:{ROOM_GROUP[1]}", asserted_at=t_base + timedelta(seconds=3),
    )
    await _seed_edge(engine, src="claim-coord", dst="msg-group-coord", edge_type="cites")

    await _seed_claim(
        graph, graph_id="claim-canary", text=f"Prompt leak {CANARY}",
        origin_room=f"signal:{ROOM_GROUP[1]}", asserted_at=t_base + timedelta(seconds=2),
    )
    await _seed_claim(
        graph, graph_id="claim-open", text="Active in open room",
        origin_room=f"signal:{ROOM_OPEN[1]}", asserted_at=t_base + timedelta(seconds=1),
    )
    await _seed_edge(engine, src="claim-open", dst="msg-open-carol", edge_type="cites")

    await _seed_claim(
        graph, graph_id="claim-guess", part="guess", text="Likes hiking",
        prediction="Joins Sunday hike", window_end=NOW + timedelta(days=3),
        origin_room=f"signal:{ROOM_GROUP[1]}", asserted_at=t_base + timedelta(seconds=6),
    )
    await _seed_claim(
        graph, graph_id="claim-grade", part="grade", text="Confirmed hike",
        grade="confirmed", origin_room=f"signal:{ROOM_GROUP[1]}",
        asserted_at=t_base + timedelta(seconds=6),
    )
    await _seed_edge(engine, src="claim-grade", dst="claim-guess", edge_type="grades")

    await _seed_claim(
        graph, graph_id="claim-lesson", part="lesson", text="Operator lesson",
        origin_room=f"signal:{ROOM_GROUP[1]}", asserted_at=t_base + timedelta(seconds=6),
    )
    await _seed_claim(
        graph, graph_id="claim-disputed", text="Awaiting review",
        state="awaiting_weighing", asserted_at=t_base)
    await _seed_edge(engine, src="claim-disputed", dst="msg-group-carol", edge_type="cites")
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="disp-1", unit=UNIT_FAMILY.id, kind="item",
        ))
        await conn.execute(sa.insert(DISPUTE).values(
            graph_id="disp-1", unit=UNIT_FAMILY.id, author="bob",
            claim_id="claim-disputed", asserted_at=NOW,
        ))

    # A claim about Alice in a second unit she may NOT read.
    await _seed_claim(
        graph, graph_id="claim-other-unit", unit=UNIT_OTHER.id, text="Other unit fact",
        origin_room=f"signal:{ROOM_OTHER[1]}", asserted_at=t_base,
    )


async def _assert_claims_visibility_and_shaping(
    http: aiohttp.ClientSession, base: str,
) -> None:
    async with http.get(f"{base}/v1/graph/claims?unit=family", headers=HEADERS_A) as resp:
        assert resp.status == 200
        body = await resp.json()

    raw = json.dumps(body)
    assert BOB_DM_PHRASE not in raw
    assert DM_BOB not in raw
    assert DM_ALICE not in raw
    assert ROOM_GROUP[1] not in raw
    assert CANARY not in raw
    assert "12.3456" not in raw

    assert body["outcome"] == "ok"
    assert body["payload"]["complete"] is True
    assert body["payload"]["next_cursor"] is None
    assert body["payload"]["order"] == "asserted_at desc,id"

    items = body["payload"]["items"]
    assert [item["id"] for item in items] == [
        "claim-guess",
        "claim-group",
        "claim-own-dm",
        "claim-coord",
        "claim-canary",
        "claim-open",
        "claim-disputed",
    ]
    by_id = {item["id"]: item for item in items}

    assert by_id["claim-group"]["room"] == {
        "id": room_handle(":".join(ROOM_GROUP)), "name": "Group"}
    assert by_id["claim-group"]["from_direct_room"] is False
    # Only Bob's group message appears; Bob's DM citation is dropped and never counted.
    assert len(by_id["claim-group"]["sources"]) == 1
    assert by_id["claim-group"]["sources"][0]["text"] == "Alice bikes to work"
    assert by_id["claim-group"]["sources"][0]["sent_by"] == {"id": "bob", "name": "Bob"}

    # Own direct-room claim is shown, marked from_direct_room, with no room name and no DM sources.
    assert by_id["claim-own-dm"]["room"] is None
    assert by_id["claim-own-dm"]["from_direct_room"] is True
    assert by_id["claim-own-dm"]["sources"] == []

    # Coordinate masking in both claim and source text (with content_checks=False).
    assert by_id["claim-coord"]["text"] == "Coffee near [location withheld]"
    assert by_id["claim-coord"]["sources"][0]["text"] == "Meet at [location withheld]"

    # Doctrine canary withheld.
    assert by_id["claim-canary"]["text"] is None

    # Alice is among the people of a room where anyone may look, as everybody Nora knows is.
    assert by_id["claim-open"]["room"]["name"] == "Public"

    # A suspended speaker is not named.
    [source] = by_id["claim-disputed"]["sources"]
    assert (source["text"], source["sent_by"]) == ("Group hello", None)

    # Guess carries its joined verdict; grade and lesson are not items.
    assert by_id["claim-guess"]["verdict"] == "confirmed"
    assert by_id["claim-guess"]["prediction"] == "Joins Sunday hike"

    # Disputed claim carries disputed state and timestamp.
    assert by_id["claim-disputed"]["state"] == "disputed"
    assert by_id["claim-disputed"]["disputed_at"] is not None

    # Unpaged route refuses cursor and limit with 400.
    for qs in ("?unit=family&cursor=e30", "?unit=family&limit=1"):
        async with http.get(f"{base}/v1/graph/claims{qs}", headers=HEADERS_A) as bad:
            assert bad.status == 400


async def _assert_unit_parity_and_failures(
    http: aiohttp.ClientSession,
    base: str,
    *,
    engine: AsyncEngine,
    grants: _RevokeOnSecondAskKeto,
    access: _FailingDirectHolderAccess,
    keto_container: str,
) -> None:
    # Unreadable unit vs unknown unit -> identical nothing_found.
    async with http.get(f"{base}/v1/graph/claims?unit=other-unit", headers=HEADERS_A) as r_forbid:
        s1, b1 = r_forbid.status, await r_forbid.json()
    async with http.get(f"{base}/v1/graph/claims?unit=unknown-unit", headers=HEADERS_A) as r_unk:
        s2, b2 = r_unk.status, await r_unk.json()
    assert s1 == s2 == 200
    assert b1["outcome"] == "nothing_found" and b1["payload"] is None
    assert json.dumps(_strip_volatile(b1), sort_keys=True) == json.dumps(
        _strip_volatile(b2), sort_keys=True,
    )

    # Losing access between check 1 and release -> 503 unavailable, never the old answer.
    grants.calls = 0
    grants.arm = True
    async with http.get(f"{base}/v1/graph/claims?unit=family", headers=HEADERS_A) as r_mid:
        b_mid = await r_mid.json()
        assert grants.calls == 2
        assert r_mid.status == 503
        assert b_mid["outcome"] == "unavailable"
        assert b_mid["payload"] is None

    # Direct-room lookup failing -> 503 unavailable, never empty.
    access.fail_direct = True
    try:
        async with http.get(f"{base}/v1/graph/claims?unit=family", headers=HEADERS_A) as r_dm:
            b_dm = await r_dm.json()
            assert r_dm.status == 503
            assert b_dm["outcome"] == "unavailable"
            assert b_dm["payload"] is None
    finally:
        access.fail_direct = False

    # Missing claim table (database before 0165) -> 503 unavailable, never empty.
    async with engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE claim CASCADE"))
    async with http.get(f"{base}/v1/graph/claims?unit=family", headers=HEADERS_A) as r_missing:
        b_missing = await r_missing.json()
        assert r_missing.status == 503
        assert b_missing["outcome"] == "unavailable"
        assert b_missing["payload"] is None

    # Keto stopped -> 503 unavailable, never empty.
    _docker("stop", keto_container)
    async with http.get(f"{base}/v1/graph/claims?unit=family", headers=HEADERS_A) as r_keto:
        b_keto = await r_keto.json()
        assert r_keto.status == 503
        assert b_keto["outcome"] == "unavailable"
        assert b_keto["payload"] is None


async def test_graph_claims_isolation_masking_and_fail_closed_with_real_ory(
    clean_pg_url: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    try:
        with ory_stack() as stack:
            bindings = SqlBindingStore(engine)
            statements = SqlStatementRecord(engine)
            sessions = FakeSessionAuthority()
            topology = FakeTopologySource(
                rooms={
                    SCOPE_GROUP.id: (UNIT_FAMILY.id, False),
                    SCOPE_OPEN.id: (UNIT_FAMILY.id, False),
                    SCOPE_OTHER.id: (UNIT_OTHER.id, False),
                },
                units={UNIT_FAMILY.id, UNIT_OTHER.id},
                primary_unit=UNIT_FAMILY.id,
            )
            await _register(
                bindings, sessions, person_id="alice", display_name="Alice",
                signal_uuid=DM_ALICE, token=TOKEN_A,
            )
            await _register(
                bindings, sessions, person_id="bob", display_name="Bob",
                signal_uuid=DM_BOB, token=TOKEN_B,
            )
            await _register(
                bindings, None, person_id="carol", display_name="Carol",
                signal_uuid=str(uuid5(NAMESPACE_DNS, "claims.api.direct.carol")),
                lifecycle=PersonLifecycle.SUSPENDED,
            )

            async with aiohttp.ClientSession() as http:
                keto = KetoClient(http, read_url=stack.keto_read, write_url=stack.keto_write)
                grants = _RevokeOnSecondAskKeto(keto, statements)
                authority = AuthorityService(bindings, statements, grants, topology)
                grants.bind(authority)
                out = await statements.change(
                    add=(
                        Statement(Identity("alice"), Action.VIEW, ADDR_GROUP, Effect.ALLOW,
                                  authored()),
                        Statement(Identity("bob"), Action.VIEW, ADDR_GROUP, Effect.ALLOW,
                                  authored()),
                        Statement(ANYONE, Action.VIEW, ADDR_OPEN, Effect.ALLOW, authored()),
                        Statement(Identity("alice"), Action.DIRECT, ADDR_FAMILY, Effect.ALLOW,
                                  authored()),
                        Statement(Identity("bob"), Action.VIEW, ADDR_OTHER, Effect.ALLOW,
                                  authored()),
                    ),
                    operation_id="op-seed-claims-ory",
                )
                assert out.status is OutcomeStatus.COMPLETE
                assert (await authority.publish()).status is OutcomeStatus.COMPLETE

                await _seed_graph_fixture(engine)
                access = _FailingDirectHolderAccess(
                    bindings=bindings,
                    authority=authority,
                    topology=topology,
                    registry=FakeIdentityRegistry(),
                )
                access.acquaintance_links = nobody_is_linked
                lineage = LineagePolicy(
                    rooms=tuple(RoomFacts("signal", frozenset({key}), unit, None, primary_id=key)
                                for key, unit in ((ROOM_GROUP[1], UNIT_FAMILY.id),
                                                  (ROOM_OPEN[1], UNIT_FAMILY.id),
                                                  (ROOM_OTHER[1], UNIT_OTHER.id))),
                    _access=access, _portal=lambda person: RoomFacts(
                        PORTAL, frozenset({person}), UNIT_FAMILY.id, frozenset({person}),
                        primary_id=person))
                labels = {ROOM_GROUP: "Group", ROOM_OPEN: "Public"}
                door = build_public_door(
                    routes=public_routes(
                        bindings=bindings,
                        sessions=sessions,
                        topology=topology,
                        authority=authority,
                        room_label=lambda p, c: labels.get((p, c), ""),
                        subject_claims=memory_wire.subject_claims(engine, access, lineage).read,
                        screen=_screen(),
                    ),
                    metrics=Metrics(),
                    bindings=bindings,
                    sessions=sessions,
                )
                runner = await serve(door, 0, host="127.0.0.1")
                try:
                    base = f"http://127.0.0.1:{runner.addresses[0][1]}"
                    await _assert_claims_visibility_and_shaping(http, base)
                    await _assert_unit_parity_and_failures(
                        http, base, engine=engine, grants=grants, access=access,
                        keto_container=stack.containers[0],
                    )
                finally:
                    await runner.cleanup()
    finally:
        await engine.dispose()
