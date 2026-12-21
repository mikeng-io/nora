"""Web tests for `POST /v1/intake/operations` and `GET /v1/intake/operations/{id}`: a person
disputes or forgets a claim about themselves through the real `SqlMemoryIntake` and claims read."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import SESSION_COOKIE_NAME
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
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, FORGET_REQUEST, GRAPH_STIMULUS
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.schema import MEMORY_OPERATION
from nora.memory.wire import memory_intake, subject_claims
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.testing import FakeClaim, FakeMemoryOperations
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_item_registration import (
    _UNIT,
    _registration,
    engine,  # noqa: F401
)

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
PORTAL_ORIGIN = "https://portal.example"
WS = Scope(ScopeKind.WORKSPACE, "home")
UNIT = Scope(ScopeKind.UNIT, _UNIT)
OTHER_UNIT = Scope(ScopeKind.UNIT, "other-unit")
ROOM_A = ("signal", "room-a")
ROOM_OTHER = ("signal", "room-other")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_OTHER = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OTHER))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
TOKEN_A = "synthetic-intake-token-a"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-intake-token-b"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}
VIEW_A = (
    Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
    Statement(Identity("bob"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
)


class _RevokeOnSecondAsk(FakeGrantStore):
    """Releases every room view between the first access question and the second."""

    def __init__(self, statements: FakeStatementRecord) -> None:
        super().__init__()
        self.statements = statements
        self.authority: AuthorityService | None = None
        self.arm = False
        self.calls = 0

    async def ask(self, questions: Any, registry: Any) -> Any:
        if self.arm:
            self.calls += 1
            if self.calls == 2 and self.authority is not None:
                self.arm = False
                out = await self.statements.change(release=VIEW_A, operation_id="op-revoke")
                assert out.status is OutcomeStatus.COMPLETE
                assert (await self.authority.publish()).status is OutcomeStatus.COMPLETE
        return await super().ask(questions, registry)


async def _person(
    bindings: FakeBindingStore, sessions: FakeSessionAuthority, person_id: str, token: str,
) -> None:
    await bindings.register(
        person=ManagedPerson(
            person_id=person_id, lifecycle=PersonLifecycle.ACTIVE, display_name=person_id,
        ),
        account=ManagedAccount(
            account_id=f"acct-{person_id}", person_id=person_id, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
            state=AccountState.BOUND,
        ),
    )
    sessions.mint(token, PersonSession(
        session_id=f"sess-{person_id}", external_id=person_id, authenticated_at=NOW,
        expires_at=NOW + timedelta(days=1), methods=("code",),
    ))


async def _claim(
    engine: Any, claim_id: str, *, about: str = "alice", unit: str = _UNIT,
    room: str = "signal:room-a", exposure: str = "external", replaces: str | None = None,
    state: str = "live",
) -> None:
    row = {
        "id": claim_id, "unit": unit, "kind": "claim", "basis": "inferred", "part": "fact",
        "reasoning": "told", "confidence": "high", "state": state, "exposure": exposure,
        "writer": "fixture", "origin_room": room, "identities": [about], "asserted_at": NOW,
        "content": {"text": f"generated {claim_id}"},
    }
    graph = SqlCognitiveGraph(engine)
    if replaces is None:
        await graph.create(CLAIM, row)
    else:
        await graph.revise(CLAIM, {**row, "replaces": replaces})


async def _world(engine: Any, store: Any = None) -> dict[str, Any]:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = _RevokeOnSecondAsk(statements)
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_OTHER.id: (OTHER_UNIT.id, False)},
        units={UNIT.id: WS.id, OTHER_UNIT.id: WS.id}, workspaces={WS.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    grants.authority = authority
    await _person(bindings, sessions, "alice", TOKEN_A)
    await _person(bindings, sessions, "bob", TOKEN_B)
    assert (await statements.change(add=VIEW_A, operation_id="op-seed")).status is (
        OutcomeStatus.COMPLETE
    )
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    for claim_id in ("claim-1", "claim-2", "claim-old", "claim-old-retired"):
        await _claim(engine, claim_id)
    await _claim(engine, "claim-new", replaces="claim-old")
    await _claim(engine, "claim-retired", replaces="claim-old-retired", state="retired")
    await _claim(engine, "claim-bob", about="bob")
    await _claim(engine, "claim-internal", exposure="internal")
    await _claim(engine, "claim-other-dm", room="signal:dm-bob")
    await _claim(engine, "claim-other-unit", unit=OTHER_UNIT.id, room="signal:room-other")
    await _claim(engine, "claim-location", exposure="location")
    reader = subject_claims(engine).read
    common = {"bindings": bindings, "sessions": sessions, "topology": topology,
              "authority": authority}
    app = build_public_door(
        routes=public_routes(**common, subject_claims=reader, screen=lambda _text: None),
        operations=public_operations(
            topology=topology, authority=authority,
            memory_operations=store or memory_intake(engine, _registration()),
            claim_sight=reader,
        ),
        metrics=Metrics(), bindings=bindings, sessions=sessions, portal_origin=PORTAL_ORIGIN,
    )
    return {"app": app, "grants": grants}


@pytest.fixture
async def client(engine: Any, aiohttp_client: Any) -> Any:
    world = await _world(engine)
    http = await aiohttp_client(world["app"])
    http.grants = world["grants"]
    return http


async def _send(
    client: Any, subject: str, *, kind: str = "dispute", unit: str = _UNIT,
    op_id: str | None = None, headers: dict[str, str] = HEADERS_A,
) -> tuple[int, dict[str, Any]]:
    body = {"id": op_id or str(uuid4()), "kind": kind, "unit": unit, "subject": subject}
    resp = await client.post("/v1/intake/operations", json=body, headers=headers)
    return resp.status, await resp.json()


async def _shown(client: Any, headers: dict[str, str] = HEADERS_A) -> set[str]:
    resp = await client.get(f"/v1/graph/claims?unit={_UNIT}", headers=headers)
    assert resp.status == 200
    return {item["id"] for item in (await resp.json())["payload"]["items"]}


async def _count(engine: Any, table: sa.Table, *where: Any) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table).where(*where)))


async def _state(engine: Any, claim_id: str) -> str:
    async with engine.connect() as conn:
        return str(await conn.scalar(sa.select(CLAIM.c.state).where(CLAIM.c.id == claim_id)))


async def _effects(engine: Any) -> tuple[int, int, int]:
    return (
        await _count(engine, DISPUTE), await _count(engine, FORGET_REQUEST),
        await _count(engine, GRAPH_STIMULUS),
    )


@pytest.mark.parametrize(("kind", "table"), [("dispute", DISPUTE), ("forget", FORGET_REQUEST)])
async def test_a_dispute_or_forget_completes_hides_the_claim_and_reads_back(
    engine: Any, client: Any, kind: str, table: sa.Table,
) -> None:
    assert "claim-1" in await _shown(client)
    stimuli = await _count(engine, GRAPH_STIMULUS)
    status, body = await _send(client, "claim-1", kind=kind)
    assert status == 200 and body["outcome"] == "complete", body
    assert body["payload"]["reason"] is None and body["payload"]["subject"] == "claim-1"
    assert "claim-1" not in await _shown(client)

    back = await client.get(f"/v1/intake/operations/{body['payload']['id']}", headers=HEADERS_A)
    assert back.status == 200 and (await back.json())["payload"] == body["payload"]
    other = await client.get(f"/v1/intake/operations/{body['payload']['id']}", headers=HEADERS_B)
    assert (await other.json())["outcome"] == "nothing_found"
    assert await _count(engine, table, table.c.author == "alice") == 1
    assert await _count(engine, GRAPH_STIMULUS) == stimuli + 1


async def test_the_same_send_twice_acts_once_and_another_effect_on_its_id_conflicts(
    engine: Any, client: Any,
) -> None:
    op_id = str(uuid4())
    first = await _send(client, "claim-1", op_id=op_id)
    effects = await _effects(engine)
    client.grants.down = True  # a repeat answers its record before anything is asked
    second = await _send(client, "claim-1", op_id=op_id)
    assert first[1]["outcome"] == second[1]["outcome"] == "complete"
    assert first[1]["payload"] == second[1]["payload"]
    assert await _effects(engine) == effects and effects[0] == 1
    assert await _count(engine, MEMORY_OPERATION) == 1

    for kind, subject in (("forget", "claim-1"), ("dispute", "claim-2")):
        status, body = await _send(client, subject, kind=kind, op_id=op_id)
        assert status == 200 and body["outcome"] == "rejected"
        assert body["payload"]["reason"] == "operation_conflict"
    assert await _effects(engine) == effects and await _state(engine, "claim-2") == "live"
    client.grants.down = False

    status, body = await _send(client, "claim-bob", op_id=op_id, headers=HEADERS_B)
    assert body["outcome"] == "complete" and await _state(engine, "claim-bob") == "hidden"
    assert await _count(engine, MEMORY_OPERATION) == 2


async def test_a_claim_its_subject_disputed_can_still_be_forgotten_once(
    engine: Any, client: Any,
) -> None:
    assert (await _send(client, "claim-1"))[1]["outcome"] == "complete"
    assert "claim-1" not in await _shown(client)

    status, body = await _send(client, "claim-1", kind="forget", headers=HEADERS_B)
    assert body["payload"]["reason"] == "no_such_claim", body
    status, body = await _send(client, "claim-1")  # a second dispute finds nothing
    assert body["payload"]["reason"] == "no_such_claim", body
    assert await _count(engine, FORGET_REQUEST) == 0

    status, body = await _send(client, "claim-1", kind="forget")
    assert status == 200 and body["outcome"] == "complete", body
    assert await _count(engine, FORGET_REQUEST, FORGET_REQUEST.c.author == "alice") == 1
    status, body = await _send(client, "claim-1", kind="forget")
    assert body["payload"]["reason"] == "no_such_claim", body
    assert await _count(engine, FORGET_REQUEST) == 1


@pytest.mark.parametrize("kind", ["dispute", "forget"])
async def test_a_claim_the_actor_cannot_see_is_one_no_such_claim(
    engine: Any, client: Any, kind: str,
) -> None:
    cases = (
        ("claim-bob", _UNIT), ("claim-internal", _UNIT), ("claim-other-dm", _UNIT),
        ("claim-other-unit", OTHER_UNIT.id), ("claim-location", _UNIT),
        ("claim-unknown", _UNIT),
    )
    answers = set()
    for subject, unit in cases:
        status, body = await _send(client, subject, kind=kind, unit=unit)
        assert status == 200 and body["payload"]["reason"] == "no_such_claim", subject
        echoed = ("id", "subject", "unit", "recorded_at")
        payload = {k: v for k, v in body["payload"].items() if k not in echoed}
        answers.add(json.dumps({**body, "payload": payload, "when": None, "trace": None}))
    assert len(answers) == 1
    assert await _count(engine, DISPUTE) == await _count(engine, FORGET_REQUEST) == 0
    for subject, _ in cases[:-1]:
        assert await _state(engine, subject) == "live"


@pytest.mark.parametrize("kind", ["dispute", "forget"])
async def test_a_superseded_id_is_stale_and_names_the_current_claim(
    engine: Any, client: Any, kind: str,
) -> None:
    status, body = await _send(client, "claim-old", kind=kind)
    assert status == 200 and body["outcome"] == "rejected"
    assert (body["payload"]["reason"], body["payload"]["current"]) == ("stale_claim", "claim-new")
    assert "claim-new" in await _shown(client)
    assert await _count(engine, DISPUTE) == await _count(engine, FORGET_REQUEST) == 0


async def test_a_superseded_id_whose_successor_retired_is_no_such_claim(
    engine: Any, client: Any,
) -> None:
    # Accepted for now: the engine's revision walk drops a retired head, so no current is named.
    assert "claim-retired" in await _shown(client)
    status, body = await _send(client, "claim-old-retired")
    assert status == 200 and body["outcome"] == "rejected"
    assert (body["payload"]["reason"], body["payload"]["current"]) == ("no_such_claim", None)
    assert await _state(engine, "claim-retired") == "retired"
    assert await _count(engine, DISPUTE) == 0


async def test_access_lost_before_the_write_rejects_and_changes_nothing(
    engine: Any, client: Any,
) -> None:
    client.grants.arm = True
    status, body = await _send(client, "claim-1")
    assert client.grants.calls == 2
    assert status == 200 and body["payload"]["reason"] == "no_such_claim"
    assert await _state(engine, "claim-1") == "live" and await _count(engine, DISPUTE) == 0


async def test_unreachable_authority_is_unavailable_and_records_nothing(
    engine: Any, client: Any,
) -> None:
    client.grants.down = True
    status, body = await _send(client, "claim-1")
    assert status == 503 and body["outcome"] == "unavailable" and body["payload"] is None
    assert await _state(engine, "claim-1") == "live"
    assert await _count(engine, MEMORY_OPERATION) == 0


async def test_a_cookie_needs_the_portal_origin_and_a_bearer_needs_none(
    engine: Any, client: Any,
) -> None:
    cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN_A}"}
    for headers in (cookie, {**cookie, "Origin": "https://evil.example"}):
        status, _body = await _send(client, "claim-1", headers=headers)
        assert status == 403
    assert await _state(engine, "claim-1") == "live"
    assert await _count(engine, MEMORY_OPERATION) == 0
    status, body = await _send(client, "claim-1", headers={**cookie, "Origin": PORTAL_ORIGIN})
    assert status == 200 and body["outcome"] == "complete"


async def test_undeclared_kinds_and_malformed_bodies_are_400_and_the_contract_matches(
    engine: Any, client: Any,
) -> None:
    for body in (
        {"id": str(uuid4()), "kind": "message", "unit": _UNIT, "text": "hello"},
        {"id": str(uuid4()), "kind": "stop", "unit": _UNIT, "subject": "claim-1"},
        {"id": str(uuid4()), "kind": "dispute", "unit": _UNIT, "subject": " claim-1"},
        {"id": str(uuid4()), "kind": "dispute", "unit": _UNIT, "subject": "claim-1",
         "delete_now": True},
    ):
        resp = await client.post("/v1/intake/operations", json=body, headers=HEADERS_A)
        assert resp.status == 400, body
    assert await _count(engine, MEMORY_OPERATION) == 0
    assert await _state(engine, "claim-1") == "live"

    doc = await (await client.get("/v1/contract", headers=HEADERS_A)).json()
    doc_pairs = {(m.lower(), path) for path, ms in doc["paths"].items() for m in ms}
    router_pairs = {
        (route.method.lower(), route.resource.canonical)
        for route in client.app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    assert doc_pairs == router_pairs
    assert {("post", "/v1/intake/operations"), ("get", "/v1/intake/operations/{id}")} <= doc_pairs


async def test_a_commit_whose_answer_is_lost_is_uncertain_and_reads_back(
    engine: Any, aiohttp_client: Any,
) -> None:
    store = FakeMemoryOperations(lose_commit=True)
    store.claims[(_UNIT, "claim-1")] = FakeClaim(("alice",))
    client = await aiohttp_client((await _world(engine, store))["app"])
    op_id = str(uuid4())
    status, body = await _send(client, "claim-1", op_id=op_id)
    assert status == 503 and body["outcome"] == "uncertain" and body["payload"] is None
    back = await (await client.get(f"/v1/intake/operations/{op_id}", headers=HEADERS_A)).json()
    assert back["outcome"] == "ok" and back["payload"]["outcome"] == "complete"
