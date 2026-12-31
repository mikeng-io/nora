"""Web tests for `POST /v1/intake/operations` and `GET /v1/intake/operations/{id}`: a person
disputes or forgets a claim about themselves through the real `SqlMemoryIntake` and claims read."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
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
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.identity import Identifier
from nora.domain.lineage import RoomFacts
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
from nora.memory.adapters.api import UNIT_MAX_LENGTH
from nora.memory.adapters.intake_api import StopThreadOperation
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.subject_claims import SqlSubjectClaims
from nora.memory.domain.threads import thread_address
from nora.memory.wire import memory_intake, subject_claims, thread_stops
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.testing import FakeClaim, FakeMemoryOperations
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import nobody_is_linked
from tests.infra.test_item_registration import (
    _UNIT,
    _registration,
    engine,  # noqa: F401
)

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
PORTAL_ORIGIN = "https://portal.example"
UNIT = Scope(ScopeKind.UNIT, _UNIT)
OTHER_UNIT = Scope(ScopeKind.UNIT, "other-unit")
ROOM_A = ("signal", "room-a")
ROOM_OTHER = ("signal", "room-other")
SCOPE_A = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_A))
SCOPE_OTHER = Scope(ScopeKind.ROOM, room_scope_id(*ROOM_OTHER))
ADDR_A = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/room-a")
TOKEN_A = "synthetic-intake-token-a"  # noqa: S105 — synthetic test fixture
TOKEN_A_OLD = "synthetic-intake-token-a-old"  # noqa: S105 — synthetic test fixture
TOKEN_B = "synthetic-intake-token-b"  # noqa: S105 — synthetic test fixture
HEADERS_A = {"Authorization": f"Bearer {TOKEN_A}"}
HEADERS_A_OLD = {"Authorization": f"Bearer {TOKEN_A_OLD}"}
HEADERS_B = {"Authorization": f"Bearer {TOKEN_B}"}
VIEW_A = (
    Statement(Identity("alice"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
    Statement(Identity("bob"), Action.VIEW, ADDR_A, Effect.ALLOW, authored()),
)
#: The rooms as the policy lists them; who may view each is what the statements say.
ROOMS = tuple(RoomFacts("signal", frozenset({key}), unit, None, primary_id=key)
              for key, unit in ((ROOM_A[1], _UNIT), (ROOM_OTHER[1], "other-unit")))


def claims_reader(
    engine: Any, *, bindings: Any, authority: Any, topology: Any,
) -> SqlSubjectClaims:
    """The claims read over the people and statements of a test's own services, where nobody is
    linked to anybody Nora knew of before."""
    access = IdentityAccess(bindings=bindings, authority=authority, topology=topology,
                            registry=FakeIdentityRegistry())
    access.acquaintance_links = nobody_is_linked
    return subject_claims(engine, access, LineagePolicy(rooms=ROOMS, _access=access))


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


class Interleave:
    """The real `can_act`; once it says yes, `between` runs before the write is asked for."""

    def __init__(self, claims: Any) -> None:
        self._claims = claims
        self.between: Callable[[], Awaitable[None]] | None = None

    async def can_act(self, **asked: Any) -> bool:
        yes: bool = await self._claims.can_act(**asked)
        if yes and self.between is not None:
            between, self.between = self.between, None
            await between()
        return yes


@dataclass
class World:
    client: Any
    engine: Any
    grants: _RevokeOnSecondAsk
    claims: Interleave
    intake: SqlMemoryIntake
    sessions: FakeSessionAuthority


def _session(person_id: str, session_id: str, proved: datetime) -> PersonSession:
    return PersonSession(
        session_id=session_id, external_id=person_id, authenticated_at=proved,
        expires_at=proved + timedelta(days=1), methods=("code",),
        proofs=(SessionProof(completed_at=proved, second_factor=False),),
    )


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
    sessions.mint(token, _session(person_id, f"sess-{person_id}", datetime.now(UTC)))


async def make_claim(
    engine: Any, claim_id: str, *, about: tuple[str, ...] = ("alice",), unit: str = _UNIT,
    room: str = "signal:room-a", exposure: str = "external", replaces: str | None = None,
    state: str = "live", part: str = "fact",
) -> None:
    row = {
        "id": claim_id, "unit": unit, "kind": "claim", "basis": "inferred", "part": part,
        "reasoning": "told", "confidence": "high", "state": state, "exposure": exposure,
        "writer": "fixture", "origin_room": room, "identities": list(about), "asserted_at": NOW,
        "content": {"text": f"generated {claim_id}"},
        **({"grade": "holds"} if part == "grade" else {}),
    }
    graph = SqlCognitiveGraph(engine)
    if replaces is None:
        await graph.create(CLAIM, row)
    else:
        await graph.revise(CLAIM, {**row, "replaces": replaces})


async def make_world(
    engine: Any, aiohttp_client: Any, store: Any = None, metrics: Metrics | None = None,
) -> World:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    statements = FakeStatementRecord()
    grants = _RevokeOnSecondAsk(statements)
    topology = FakeTopologySource(
        rooms={SCOPE_A.id: (UNIT.id, False), SCOPE_OTHER.id: (OTHER_UNIT.id, False)},
        units={UNIT.id, OTHER_UNIT.id},
    )
    authority = AuthorityService(bindings, statements, grants, topology)
    grants.authority = authority
    await _person(bindings, sessions, "alice", TOKEN_A)
    await _person(bindings, sessions, "bob", TOKEN_B)
    sessions.mint(TOKEN_A_OLD, _session(
        "alice", "sess-alice-old", datetime.now(UTC) - timedelta(hours=1)))
    assert (await statements.change(add=VIEW_A, operation_id="op-seed")).status is (
        OutcomeStatus.COMPLETE
    )
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    for claim_id in ("claim-1", "claim-2"):
        await make_claim(engine, claim_id)
    await make_claim(engine, "claim-bob", about=("bob",))
    reader = claims_reader(engine, bindings=bindings, authority=authority, topology=topology)
    claims = Interleave(reader)
    intake = memory_intake(engine, _registration(also=("alice", "bob")))
    common = {"bindings": bindings, "sessions": sessions, "topology": topology,
              "authority": authority}
    app = build_public_door(
        routes=public_routes(**common, subject_claims=reader.read, screen=lambda _text: None),
        operations=public_operations(
            **common, statements=statements, fresh_proof_seconds=300,
            memory_operations=store or intake, claims=claims,
            thread_stops=thread_stops(engine, _registration()), thread_graph=lambda _access: None,
        ),
        metrics=metrics or Metrics(), bindings=bindings, sessions=sessions,
        portal_origin=PORTAL_ORIGIN,
    )
    return World(await aiohttp_client(app), engine, grants, claims, intake, sessions)


@pytest.fixture
async def world(engine: Any, aiohttp_client: Any) -> World:
    return await make_world(engine, aiohttp_client)


async def send(
    world: World, subject: str, *, kind: str = "dispute", unit: str = _UNIT,
    op_id: str | None = None, headers: dict[str, str] = HEADERS_A,
) -> tuple[int, dict[str, Any], str]:
    body = {"id": op_id or str(uuid4()), "kind": kind, "unit": unit, "subject": subject}
    resp = await world.client.post("/v1/intake/operations", json=body, headers=headers)
    return resp.status, await resp.json(), await resp.text()


async def shown(world: World, headers: dict[str, str] = HEADERS_A) -> set[str]:
    resp = await world.client.get(f"/v1/graph/claims?unit={_UNIT}", headers=headers)
    assert resp.status == 200
    return {item["id"] for item in (await resp.json())["payload"]["items"]}


async def count(engine: Any, table: sa.Table, *where: Any) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table).where(*where)))


async def state(engine: Any, claim_id: str) -> str:
    async with engine.connect() as conn:
        return str(await conn.scalar(sa.select(CLAIM.c.state).where(CLAIM.c.id == claim_id)))


async def effects(engine: Any) -> tuple[int, int, int]:
    return (
        await count(engine, DISPUTE), await count(engine, FORGET_REQUEST),
        await count(engine, GRAPH_STIMULUS),
    )


@pytest.mark.parametrize(("kind", "table"), [("dispute", DISPUTE), ("forget", FORGET_REQUEST)])
async def test_a_dispute_or_forget_completes_hides_the_claim_and_reads_back(
    world: World, kind: str, table: sa.Table,
) -> None:
    assert "claim-1" in await shown(world)
    stimuli = await count(world.engine, GRAPH_STIMULUS)
    status, body, _ = await send(world, "claim-1", kind=kind)
    assert status == 200 and body["outcome"] == "complete", body
    assert body["payload"]["reason"] is None and body["payload"]["subject"] == "claim-1"
    assert "current" not in body["payload"]
    assert "claim-1" not in await shown(world)
    assert await count(world.engine, table, table.c.author == "alice") == 1
    assert await count(world.engine, GRAPH_STIMULUS) == stimuli + 1

    back = await world.client.get(
        f"/v1/intake/operations/{body['payload']['id']}", headers=HEADERS_A)
    assert back.status == 200 and (await back.json())["payload"] == body["payload"]


async def test_the_same_send_twice_acts_once_and_another_subject_on_its_id_changes_nothing(
    world: World,
) -> None:
    op_id = str(uuid4())
    first = await send(world, "claim-1", op_id=op_id)
    applied = await effects(world.engine)
    world.grants.down = True  # a repeat answers its record before anything is asked
    second = await send(world, "claim-1", op_id=op_id)
    assert first[1]["outcome"] == second[1]["outcome"] == "complete"
    assert first[1]["payload"] == second[1]["payload"]
    assert await effects(world.engine) == applied and applied[0] == 1
    assert await count(world.engine, MEMORY_OPERATION) == 1

    for kind, subject in (("forget", "claim-1"), ("dispute", "claim-2")):
        status, body, _ = await send(world, subject, kind=kind, op_id=op_id)
        assert status == 200 and body["outcome"] == "rejected"
        assert body["payload"]["reason"] == "operation_conflict"
    assert await effects(world.engine) == applied
    assert await state(world.engine, "claim-2") == "live"
    assert await count(world.engine, MEMORY_OPERATION) == 1
    world.grants.down = False

    status, body, _ = await send(world, "claim-bob", op_id=op_id, headers=HEADERS_B)
    assert body["outcome"] == "complete" and await state(world.engine, "claim-bob") == "hidden"
    assert await count(world.engine, MEMORY_OPERATION) == 2


async def test_a_forget_needs_a_fresh_proof_and_a_dispute_does_not(world: World) -> None:
    status, body, _ = await send(world, "claim-1", kind="forget", headers=HEADERS_A_OLD)
    assert (status, body) == (
        403, {"error": "fresh_proof_required", "step": "sign_in", "steps": ["code"]})
    assert await count(world.engine, MEMORY_OPERATION) == 0
    assert await state(world.engine, "claim-1") == "live"

    status, body, _ = await send(world, "claim-1", headers=HEADERS_A_OLD)
    assert status == 200 and body["outcome"] == "complete", body
    status, body, _ = await send(world, "claim-2", kind="forget")
    assert status == 200 and body["outcome"] == "complete", body
    assert await count(world.engine, FORGET_REQUEST, FORGET_REQUEST.c.author == "alice") == 1


async def test_a_record_reads_back_only_to_its_actor_and_the_read_writes_nothing(
    world: World,
) -> None:
    _, body, _ = await send(world, "claim-1")
    op_id = body["payload"]["id"]
    before = (await count(world.engine, MEMORY_OPERATION), await effects(world.engine))
    other = await world.client.get(f"/v1/intake/operations/{op_id}", headers=HEADERS_B)
    assert (await other.json())["outcome"] == "nothing_found"
    own = await world.client.get(f"/v1/intake/operations/{op_id}", headers=HEADERS_A)
    assert own.status == 200 and (await own.json())["payload"]["id"] == op_id
    assert (await count(world.engine, MEMORY_OPERATION), await effects(world.engine)) == before


async def test_access_lost_before_the_write_rejects_and_changes_nothing(world: World) -> None:
    world.grants.arm = True
    status, body, _ = await send(world, "claim-1")
    assert world.grants.calls == 2
    assert status == 200 and body["payload"]["reason"] == "no_such_claim"
    assert await state(world.engine, "claim-1") == "live"
    assert await count(world.engine, DISPUTE) == 0


async def test_unreachable_authority_is_unavailable_and_records_nothing(world: World) -> None:
    world.grants.down = True
    status, body, _ = await send(world, "claim-1")
    assert status == 503 and body["outcome"] == "unavailable" and body["payload"] is None
    assert await state(world.engine, "claim-1") == "live"
    assert await count(world.engine, MEMORY_OPERATION) == 0


@pytest.mark.parametrize("kind", ["dispute", "forget"])
async def test_an_operation_that_cannot_be_linked_to_its_person_is_refused_and_changes_nothing(
    engine: Any, aiohttp_client: Any, kind: str,
) -> None:
    # The registration knows neither alice nor bob.
    world = await make_world(engine, aiohttp_client, memory_intake(engine, _registration()))
    before = await effects(engine)

    status, body, _ = await send(world, "claim-1", kind=kind)

    assert status == 503 and body["outcome"] == "unavailable" and body["payload"] is None
    assert await state(engine, "claim-1") == "live"
    assert await effects(engine) == before
    assert await count(engine, MEMORY_OPERATION) == 0


async def test_a_cookie_needs_the_portal_origin_and_a_bearer_needs_none(world: World) -> None:
    cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={TOKEN_A}"}
    for headers in (cookie, {**cookie, "Origin": "https://evil.example"}):
        status, _body, _ = await send(world, "claim-1", headers=headers)
        assert status == 403
    assert await state(world.engine, "claim-1") == "live"
    assert await count(world.engine, MEMORY_OPERATION) == 0
    status, body, _ = await send(world, "claim-1", headers={**cookie, "Origin": PORTAL_ORIGIN})
    assert status == 200 and body["outcome"] == "complete"


async def test_undeclared_kinds_and_malformed_bodies_are_400_and_the_contract_matches(
    world: World,
) -> None:
    for body in (
        {"id": str(uuid4()), "kind": "message", "unit": _UNIT, "text": "hello"},
        {"id": str(uuid4()), "kind": "stop", "unit": _UNIT, "subject": ""},
        {"id": str(uuid4()), "kind": "stop", "unit": _UNIT, "subject": "t", "person": "bob"},
        {"id": str(uuid4()), "kind": "dispute", "unit": _UNIT, "subject": " claim-1"},
        {"id": str(uuid4()), "kind": "dispute", "unit": _UNIT, "subject": "claim-1",
         "delete_now": True},
    ):
        resp = await world.client.post("/v1/intake/operations", json=body, headers=HEADERS_A)
        assert resp.status == 400, body
    assert await count(world.engine, MEMORY_OPERATION) == 0
    assert await state(world.engine, "claim-1") == "live"

    doc = await (await world.client.get("/v1/contract", headers=HEADERS_A)).json()
    doc_pairs = {(m.lower(), path) for path, ms in doc["paths"].items() for m in ms}
    router_pairs = {
        (route.method.lower(), route.resource.canonical)
        for route in world.client.app.router.routes()
        if route.method != "HEAD" and route.resource is not None
    }
    assert doc_pairs == router_pairs
    assert {("post", "/v1/intake/operations"), ("get", "/v1/intake/operations/{id}")} <= doc_pairs


async def test_a_commit_whose_answer_is_lost_is_uncertain_and_reads_back(
    engine: Any, aiohttp_client: Any,
) -> None:
    store = FakeMemoryOperations(lose_commit=True)
    store.claims[(_UNIT, "claim-1")] = FakeClaim(("alice",))
    world = await make_world(engine, aiohttp_client, store)
    op_id = str(uuid4())
    status, body, _ = await send(world, "claim-1", op_id=op_id)
    assert status == 503 and body["outcome"] == "uncertain" and body["payload"] is None
    back = await (await world.client.get(
        f"/v1/intake/operations/{op_id}", headers=HEADERS_A)).json()
    assert back["outcome"] == "ok" and back["payload"]["outcome"] == "complete"


def test_intake_without_people_s_fresh_proof_does_not_build() -> None:
    with pytest.raises(ValueError, match="fresh_proof_seconds"):
        public_operations(
            topology=FakeTopologySource(), authority=object(),  # type: ignore[arg-type]
            memory_operations=FakeMemoryOperations(), claims=FakeMemoryOperations(),
            thread_stops=object(), thread_graph=lambda _access: None,  # type: ignore[arg-type]
        )


async def test_no_log_line_metric_or_span_names_a_claim_unit_person_or_text(
    engine: Any, aiohttp_client: Any, caplog: pytest.LogCaptureFixture, exported_spans: Any,
) -> None:
    secret = f"claim-{uuid4().hex}"
    await make_claim(engine, secret)
    metrics = Metrics()
    world = await make_world(engine, aiohttp_client, metrics=metrics)
    caplog.set_level(logging.DEBUG)
    await send(world, secret, kind="forget")
    await send(world, f"claim-{uuid4().hex}", headers=HEADERS_B)
    world.grants.down = True
    await send(world, "claim-2")
    world.grants.down = False
    await world.intake.dispute(unit=_UNIT, author="bob", claim_id="claim-bob", at=NOW)
    held = [record.getMessage() for record in caplog.records]
    held += [str(span.attributes) + span.name for span in exported_spans.get_finished_spans()]
    held.append(metrics.render())
    assert "intake" in held[-1]  # the operations were counted, by contract, kind and outcome
    for needle in (secret, "claim-2", "claim-bob", _UNIT, "alice", "bob", "generated "):
        assert not any(needle in line for line in held), needle


def test_the_address_of_a_matter_in_the_longest_unit_id_fits_what_a_stop_takes() -> None:
    address = thread_address("u" * UNIT_MAX_LENGTH, f"intention:{uuid4().hex}")

    taken = StopThreadOperation(id=uuid4(), kind="stop", unit=_UNIT, subject=address)

    assert taken.subject == address
