"""`GET /v1/changes` on the public door: its headers and closed frames, the answers it refuses
with, what closing the door leaves, and what its spans, logs and metrics may hold."""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from aiohttp.test_utils import TestClient, TestServer
from jsonschema import Draft202012Validator
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door, public_routes
from nora.documents import DocumentChangeAudience
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.authentication import PersonSession
from nora.domain.changes import CHANGE_SHAPES, ChangeFeed, ChangeKind, ChangeShape
from nora.domain.documents import WRITTEN_COLLECTIONS, document_change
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
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, named_viewable_rooms
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import ChangeHub, ChangesRoute, ChangeTimings, build_door
from nora.web.v1.changes import notice_frame
from nora.web.v1.changes_route import add_changes_path
from tests.fakes import ManualClock
from tests.unit.test_live_change_streams import _SlowGrants

TIMINGS = ChangeTimings(
    keepalive=10.0, decide=1.0, check=30.0, check_timeout=5.0, life=100.0,
    per_person=2, total=3, slow_bound=3,
)
PERSON = "person-planted-5c1e"
ROOM = ("signal", "conv-planted-77a9")
TOKEN = "synthetic-live-change-web-token"  # noqa: S105 — synthetic test fixture
OTHER_TOKEN = "synthetic-live-change-web-token-2"  # noqa: S105 — synthetic test fixture
OTHER = "other"
SESSION = "sess-planted-0b2d"
PLANTED = (PERSON, ROOM[1], TOKEN, SESSION, "Planted Room Label")
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
LONG = ChangeTimings(**{**TIMINGS.__dict__, "life": 10_000.0})  # room for 20 losses and gains
SEAT = Statement(Identity(PERSON), Action.VIEW,
                 ResourceAddress(ResourceKind.GROUP_ROOM, f"{ROOM[0]}/{ROOM[1]}"),
                 Effect.ALLOW, authored())


async def _noop() -> None:
    return None


async def _world(timings: ChangeTimings = TIMINGS) -> dict[str, Any]:
    clock = ManualClock()
    scope = Scope(ScopeKind.ROOM, room_scope_id(*ROOM))
    topology = FakeTopologySource(rooms={scope.id: ("family", False)},
                                  units={"family": "home"}, workspaces={"home"})
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), _SlowGrants(clock)
    sessions = FakeSessionAuthority()
    authority = AuthorityService(bindings, statements, grants, topology)
    for person, token, session_id in ((PERSON, TOKEN, SESSION), (OTHER, OTHER_TOKEN, "s-2")):
        await bindings.register(
            person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE,
                                 display_name=person.title()),
            account=ManagedAccount(
                account_id=f"acct-{person}", person_id=person, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person}")}),
                state=AccountState.BOUND,
            ),
        )
        sessions.mint(token, PersonSession(
            session_id=session_id, external_id=person, authenticated_at=NOW,
            expires_at=NOW + timedelta(days=1), methods=("code",),
        ))
    assert (await statements.change(add=(SEAT,), operation_id="seed")
            ).status is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    named = functools.partial(named_viewable_rooms, topology=topology, authority=authority)

    async def traced(person_id: str) -> Any:  # like an instrumented access client, a span a call
        with trace.get_tracer("test.access").start_as_current_span("access.check"):
            return await named(person_id)

    hub = ChangeHub({ContractName.FILES: DocumentChangeAudience(traced)}, timings, clock)
    hub.listening(True)
    metrics = Metrics()
    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions),
        metrics=metrics, bindings=bindings, sessions=sessions,
        changes=ChangesRoute(hub=hub, start=_noop, stop=_noop),
    )
    return {"app": app, "hub": hub, "clock": clock, "sessions": sessions, "grants": grants,
            "metrics": metrics, "bindings": bindings, "statements": statements,
            "authority": authority}


async def _frame(resp: Any) -> bytes:
    return bytes(await asyncio.wait_for(resp.content.readuntil(b"\n\n"), 5))


async def _notice(world: dict[str, Any], at: float) -> None:
    await world["clock"].advance_to(at)
    world["hub"].received(document_change(ROOM, WRITTEN_COLLECTIONS))
    await world["clock"].advance_to(at + TIMINGS.decide)  # decided at the next grid point


async def test_a_stream_carries_only_closed_notices_and_its_headers_name_nothing(
    aiohttp_client: Any,
) -> None:
    world = await _world()
    client = await aiohttp_client(world["app"])
    resp = await client.get("/v1/changes", headers={**HEADERS, "Last-Event-ID": ROOM[1]})
    assert resp.status == 200
    assert {k: resp.headers[k] for k in (
        "Content-Type", "Cache-Control", "Cross-Origin-Resource-Policy",
        "X-Content-Type-Options", "X-Accel-Buffering",
    )} == {
        "Content-Type": "text/event-stream", "Cache-Control": "private, no-store",
        "Cross-Origin-Resource-Policy": "same-origin", "X-Content-Type-Options": "nosniff",
        "X-Accel-Buffering": "no",
    }
    await _notice(world, 3.0)
    raw = await _frame(resp) + await _frame(resp)
    await world["clock"].advance_to(10.0)
    raw += await _frame(resp)
    assert raw.count(b"data: ") == 2 and raw.endswith(b":\n\n")
    for line in raw.decode().splitlines():
        if line.startswith("data: "):
            body = json.loads(line[len("data: "):])
            assert set(body) == {"contract", "collection", "kind"}
            assert _declared(body)
        else:
            assert line in ("", ":")
    seen = raw.decode() + json.dumps(dict(resp.headers))
    assert not [p for p in PLANTED if p in seen]
    assert "id:" not in raw.decode()
    resp.close()


async def test_a_query_parameter_is_refused_and_only_a_person_finds_the_route(
    aiohttp_client: Any,
) -> None:
    world = await _world()
    client = await aiohttp_client(world["app"])
    assert (await client.get("/v1/changes?since=1", headers=HEADERS)).status == 400
    assert (await client.post("/v1/changes", headers=HEADERS)).status == 405

    route = ChangesRoute(hub=world["hub"], start=_noop, stop=_noop)
    operator = build_door(
        routes=(), identify=lambda _a: Caller(kind=CallerKind.OPERATOR), record=lambda *_: None,
        trace_id=lambda: None, changes=route,
    )
    op_client = await aiohttp_client(operator)
    for method in ("GET", "POST", "PUT", "DELETE"):
        resp = await op_client.request(method, "/v1/changes")
        assert resp.status == 404, method
        assert await resp.json() == {"error": "not_found"}
    doc = await (await client.get("/v1/contract", headers=HEADERS)).json()
    assert doc["paths"]["/v1/changes"]["get"]["x-nora-callers"] == ["person"]


async def _refusal(client: Any, headers: dict[str, str]) -> tuple[int, bytes, dict[str, str]]:
    resp = await client.get("/v1/changes", headers=headers)
    body = await asyncio.wait_for(resp.read(), 5)
    return resp.status, body, {k: v for k, v in resp.headers.items() if k != "Date"}


async def test_every_refusal_answers_the_same_bytes(aiohttp_client: Any) -> None:
    world = await _world()
    client = await aiohttp_client(world["app"])
    world["hub"].listening(False)
    not_listening = await _refusal(client, HEADERS)
    world["hub"].listening(True)
    held = [await client.get("/v1/changes", headers=HEADERS) for _ in range(TIMINGS.per_person)]
    assert all(r.status == 200 for r in held)
    per_person = await _refusal(client, HEADERS)
    other = {"Authorization": f"Bearer {OTHER_TOKEN}"}
    held.append(await client.get("/v1/changes", headers=other))
    assert held[-1].status == 200
    total = await _refusal(client, other)
    assert not_listening == per_person == total
    assert not_listening[0] == 503 and json.loads(not_listening[1]) == {"error": "unavailable"}
    for resp in held:
        resp.close()


@pytest.mark.parametrize("keto", ["failing", "slow"])
async def test_an_unanswered_baseline_answers_the_same_bytes_as_every_refusal(
    aiohttp_client: Any, keto: str,
) -> None:
    world = await _world()
    client = await aiohttp_client(world["app"])
    world["hub"].listening(False)
    refused = await _refusal(client, HEADERS)
    world["hub"].listening(True)
    held = await client.get("/v1/changes", headers=HEADERS)  # one of the person's two slots
    assert held.status == 200
    world["grants"].down = keto == "failing"
    world["grants"].delay = TIMINGS.check_timeout + 1 if keto == "slow" else 0.0
    answer = asyncio.ensure_future(_refusal(client, HEADERS))
    if keto == "slow":
        for _ in range(500):  # the request crosses a real socket before its slot is claimed
            if world["hub"]._total == 2:
                break
            await asyncio.sleep(0.01)
        assert world["hub"]._total == 2 and not answer.done()  # no headers before a baseline
        assert await _refusal(client, HEADERS) == refused  # the limit holds while it waits
        await world["clock"].advance_to(TIMINGS.check_timeout)
    assert await answer == refused
    assert refused[0] == 503 and json.loads(refused[1]) == {"error": "unavailable"}
    assert world["hub"]._total == 1  # the slot is free again
    held.close()


async def test_closing_the_door_ends_every_stream_and_leaves_no_task() -> None:
    world = await _world()
    stops: list[str] = []

    async def stop() -> None:
        stops.append("listener")

    world["app"] = build_public_door(
        routes=(), metrics=Metrics(), bindings=world["bindings"], sessions=world["sessions"],
        changes=ChangesRoute(hub=world["hub"], start=_noop, stop=stop),
    )
    server = TestServer(world["app"])
    client = TestClient(server)
    await client.start_server()
    streams = [await client.get("/v1/changes", headers=HEADERS) for _ in range(2)]
    assert all(r.status == 200 for r in streams)
    reads = [asyncio.ensure_future(r.content.read()) for r in streams]
    await asyncio.wait_for(server.close(), 10)  # the door alone; the client reads the end
    try:
        assert [await asyncio.wait_for(read, 5) for read in reads] == [b"", b""]  # a clean end
    finally:
        await client.close()
    assert stops == ["listener"]
    assert not [t for t in asyncio.all_tasks() if "ChangeStream" in repr(t.get_coro())]


Failure = Callable[[dict[str, Any]], Awaitable[None]]


async def _listener_lost(world: dict[str, Any]) -> None:
    world["hub"].listening(False)
    world["hub"].listening(True)


async def _unreadable(world: dict[str, Any]) -> None:
    world["hub"].missed()


async def _session_ended(world: dict[str, Any]) -> None:
    world["sessions"].end(SESSION)
    await world["clock"].advance_to(world["clock"].time() + TIMINGS.check)


async def _access_down(world: dict[str, Any]) -> None:
    world["grants"].down = True
    await world["clock"].advance_to(world["clock"].time() + TIMINGS.check)
    world["grants"].down = False


async def _life_over(world: dict[str, Any]) -> None:
    await world["clock"].advance_to(world["clock"].time() + world["hub"].timings.life)


async def _publish(world: dict[str, Any], **change: tuple[Statement, ...]) -> None:
    assert (await world["statements"].change(**change, operation_id=f"op-{uuid4()}")
            ).status is OutcomeStatus.COMPLETE
    assert (await world["authority"].publish()).status is OutcomeStatus.COMPLETE


async def _flap(world: dict[str, Any]) -> None:
    """Lose the room, then regain it: an access changed, then a content changed, a check each."""
    check = world["hub"].timings.check
    await _publish(world, release=(SEAT,))
    await world["clock"].advance_to(world["clock"].time() + check)
    await _publish(world, add=(SEAT,))
    await world["clock"].advance_to(world["clock"].time() + check)


async def _stream_span(client: Any, world: dict[str, Any], exporter: InMemorySpanExporter,
                       notices: int, fail: Failure, *, flaps: int = 0) -> Any:
    exporter.clear()
    resp = await client.get("/v1/changes", headers=HEADERS)
    for _ in range(notices):
        await _notice(world, world["clock"].time())
    for _ in range(flaps):
        await _flap(world)
    await fail(world)
    raw = await asyncio.wait_for(resp.content.read(), 5)  # returns only at the end of the stream
    told = len(CHANGE_SHAPES[ChangeFeed.FILES].collections)  # of a room lost, and one gained
    assert raw.count(b"data: ") == notices * len(WRITTEN_COLLECTIONS) + 2 * flaps * told
    assert raw.count(b'"access_changed"') == flaps * told
    await asyncio.sleep(0)
    spans = exporter.get_finished_spans()
    mine = [s for s in spans if (s.attributes or {}).get("http.route") == "/v1/changes"
            or "/v1/changes" in s.name]
    assert len(mine) == 1
    return mine[0], [s for s in spans if s.parent is not None
                     and s.parent.span_id == mine[0].context.span_id]


@pytest.mark.parametrize("fail", [_listener_lost, _unreadable, _session_ended, _access_down,
                                  _life_over])
async def test_nothing_planted_reaches_spans_logs_or_metrics_and_the_span_does_not_grow(
    aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    fail: Failure,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    world = await _world()
    client = await aiohttp_client(world["app"])
    with caplog.at_level(logging.DEBUG):
        one, one_children = await _stream_span(client, world, exporter, 1, _life_over)
        many, many_children = await _stream_span(client, world, exporter, 20, fail)
    assert len(one.attributes or {}) == len(many.attributes or {})
    assert len(one.events) == len(many.events)
    assert len(one_children) == len(many_children) == 0
    assert [s for s in exporter.get_finished_spans() if s.name == "access.check"]  # they ran
    text = caplog.text + world["metrics"].render() + repr(dict(many.attributes or {}))
    assert not [p for p in PLANTED if p in text]
    provider.shutdown()


async def test_access_notices_reach_no_span_log_or_metric_and_the_span_does_not_grow(
    aiohttp_client: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    world = await _world(LONG)
    client = await aiohttp_client(world["app"])
    with caplog.at_level(logging.DEBUG):
        one, one_children = await _stream_span(client, world, exporter, 1, _life_over, flaps=1)
        many, many_children = await _stream_span(client, world, exporter, 20, _life_over,
                                                 flaps=20)
    assert len(one.attributes or {}) == len(many.attributes or {})
    assert len(one.events) == len(many.events)
    assert len(one_children) == len(many_children) == 0
    assert [s for s in exporter.get_finished_spans() if s.name == "access.check"]  # they ran
    text = caplog.text + world["metrics"].render() + repr(dict(many.attributes or {}))
    assert not [p for p in PLANTED if p in text]
    provider.shutdown()


def _declared(notice: dict[str, Any]) -> bool:
    """Whether the contract document describes `notice` as a line of the stream."""
    paths: dict[str, Any] = {}
    schemas: dict[str, Any] = {}
    unused = cast("Any", None)
    add_changes_path(paths, schemas, ChangesRoute(hub=unused, start=unused, stop=unused))
    listed = paths["/v1/changes"]["get"]["responses"]["200"]["content"]["text/event-stream"]
    document = {**listed["schema"], "components": {"schemas": schemas}}
    return bool(Draft202012Validator(document).is_valid(notice))


@pytest.mark.parametrize("shape", CHANGE_SHAPES.values(), ids=list(CHANGE_SHAPES))
def test_the_contract_describes_every_notice_the_stream_can_send(shape: ChangeShape) -> None:
    for collection, kind in itertools.product(shape.collections, ChangeKind):
        sent = notice_frame(shape.contract, collection, kind).decode()
        assert _declared(json.loads(sent.removeprefix("data: ")))
    assert not _declared(
        {"contract": shape.contract.value, "collection": "undeclared", "kind": "content_changed"})
