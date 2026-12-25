"""The suite every server of Nora's API is run against passes a tiny bridge built from the shared
base, and each of its checks fails on a server that breaks exactly that rule."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp
import pytest
from aiohttp import web
from pydantic import BaseModel, Field

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    Read,
    ReadRequest,
)
from nora.infra.operation_records import FileOperationRecords
from nora.web.v1 import CollectionRoute, HealthPart, measured_health_route
from nora.web.v1.services import Services, issue_service_credential
from tests.web.api_conformance import Report, Sample, Server, examine, said
from tests.web.api_part_example import (
    APP,
    NORA,
    PUBLISHER,
    MemberItem,
    Platform,
    example_part,
    ok,
)

GOOD, GOOD_RECOGNISER = issue_service_credential()
OTHER, OTHER_RECOGNISER = issue_service_credential()
FOREIGN, _ = issue_service_credential()
OPERATOR, OPERATOR_RECOGNISER = issue_service_credential()
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _services() -> Services:
    return Services([(APP, GOOD_RECOGNISER), (PUBLISHER, OTHER_RECOGNISER)],
                    operator=OPERATOR_RECOGNISER)


@dataclass
class Broken:
    """What one server does otherwise: in how it is put together, on its way out, or in what it
    says of itself, which is then what is committed too."""

    parts: dict[str, Any] | None = None
    middleware: Any = None
    document: Callable[[dict[str, Any]], None] | None = None
    #: The committed document says something the server does not.
    committed: Callable[[dict[str, Any]], None] | None = None
    #: A new process keeps nothing of what the last one wrote down.
    forgets: bool = False


@pytest.fixture
def report_on(aiohttp_server: Any, tmp_path: Path) -> Callable[..., Awaitable[Report]]:
    async def _report(broken: Broken) -> Report:
        platform, starts, runs, documents = Platform(), 0, [""], []

        async def _start() -> str:
            nonlocal starts
            starts += 1
            kept = tmp_path / str(starts if broken.forgets else 0)
            part = example_part(platform, kept, _services(), **(broken.parts or {}))
            runs.append(part.run)
            if broken.middleware is not None:
                part.app.middlewares.insert(0, broken.middleware)
            if broken.document is not None:
                part.app.middlewares.insert(0, _says(broken.document))
            server = await aiohttp_server(part.app)
            return str(server.make_url(""))

        async def _effects() -> int:
            return len(platform.taken)

        address = await _start()
        documents.append(await _document(address))
        if broken.committed is not None:
            broken.committed(documents[0])

        def _new(kind: str, **more: Any) -> dict[str, Any]:
            return {"id": str(uuid4()), "kind": kind, "subject": "room/1", **more}

        return await examine(Server(
            address=address, document=documents[0], credentials={"service": GOOD}, other=OTHER,
            foreign=FOREIGN,
            operations={
                "platform.send": Sample(lambda: _new("send", text="hello"),
                                        lambda body: {**body, "text": "goodbye"}),
                "platform.vote": Sample(lambda: _new("vote", choice=1),
                                        lambda body: {**body, "choice": 2}),
                "voice.say": Sample(lambda: _new("say", text="hello", run=runs[-1]),
                                    lambda body: {**body, "text": "goodbye"}),
            },
            queries={"platform/members": {"room": "room/1"}},
            effects=_effects, restart=_start))

    return _report


async def _document(address: str) -> dict[str, Any]:
    async with aiohttp.ClientSession() as session, session.get(
            f"{address}/v1/contract", headers={"Authorization": f"Bearer {GOOD}"}) as answer:
        document: dict[str, Any] = await answer.json()
        return document


def _says(change: Callable[[dict[str, Any]], None]) -> Any:
    @web.middleware
    async def _middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        answer = await handler(request)
        if request.path != "/v1/contract" or answer.status != 200:
            return answer
        assert isinstance(answer, web.Response) and answer.body is not None
        document = json.loads(bytes(answer.body))  # type: ignore[arg-type]
        change(document)
        return web.json_response(document)

    return _middleware


async def test_a_bridge_built_from_the_base_keeps_every_rule(report_on: Any) -> None:
    report = await report_on(Broken())

    assert said(report) == []
    assert report.unchecked == []


# One server for each rule, broken in exactly that.


def _answers(change: Callable[[dict[str, Any]], None]) -> Any:
    """Every successful answer of the members' query, changed on its way out."""
    @web.middleware
    async def _middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        answer = await handler(request)
        if request.path != "/v1/platform/queries" or answer.status != 200:
            return answer
        assert isinstance(answer, web.Response) and answer.body is not None
        body = json.loads(bytes(answer.body))  # type: ignore[arg-type]
        change(body)
        return web.json_response(body)

    return _middleware


@web.middleware
async def _lets_a_foreign_credential_in(
    request: web.Request, handler: Handler,
) -> web.StreamResponse:
    if request.headers.get("Authorization") == f"Bearer {FOREIGN}":
        return web.json_response({"items": []})
    return await handler(request)


@web.middleware
async def _tells_a_stranger_more(request: web.Request, handler: Handler) -> web.StreamResponse:
    if "Authorization" not in request.headers:
        return web.json_response({"error": "unauthorized", "ask": "the bridge"}, status=401)
    return await handler(request)


@web.middleware
async def _serves_an_old_address(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.method == "DELETE" and request.path.startswith("/v1/platform/operations"):
        return web.json_response({"ok": True})
    return await handler(request)


@web.middleware
async def _lost_a_route(request: web.Request, handler: Handler) -> web.StreamResponse:
    if request.path == "/v1/voice/connections" and request.headers.get(
            "Authorization") == f"Bearer {GOOD}":
        return web.json_response({"error": "not_found"}, status=404)
    return await handler(request)


class _DoesARepeatAgain(FileOperationRecords):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ended: dict[str, str] = {}

    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        body = request.payload
        if self.ended.get(body.id) == body.text:
            await effect(request)
        answer = await super().submit(request, effect=effect)
        self.ended.setdefault(body.id, body.text)
        return answer


class _ForgetsWhatItWasFor(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        answer = await super().submit(request, effect=effect)
        if answer.outcome is OperationOutcome.REJECTED:
            return replace(answer, outcome=OperationOutcome.COMPLETE)
        return answer


class _TellsAnybody(FileOperationRecords):
    async def get(self, request: ReadRequest) -> Read[Any]:
        return await super().get(replace(
            request, caller=Caller(kind=CallerKind.SERVICE, service=APP)))


async def _ill() -> tuple[datetime, tuple[HealthPart, ...]]:
    return datetime.now(UTC), ()


def _schema(document: dict[str, Any], name: str) -> dict[str, Any]:
    fields: dict[str, Any] = document["components"]["schemas"][name]["properties"]
    return fields


def _drop(name: str) -> Callable[[dict[str, Any]], None]:
    return lambda body: body.pop(name)


def _points_nowhere(document: dict[str, Any]) -> None:
    document["paths"]["/v1/voice/connections"]["get"]["responses"]["400"]["content"][
        "application/json"]["schema"] = {"$ref": "#/components/schemas/Nothing"}


class _RoomInTheAddress(BaseModel):
    room: str = Field("", max_length=128)


async def _rooms(_request: ReadRequest) -> Read[Page[MemberItem]]:
    return ok(Page(items=(), order="id"))


ASKED_BY_ADDRESS = CollectionRoute(
    contract=ContractName.PLATFORM, collection="rooms", stable_name="platform_rooms",
    item_type=MemberItem, callers=NORA, list_handler=_rooms, query_type=_RoomInTheAddress)


BROKEN: dict[str, tuple[str, Broken]] = {
    "a reference that leads nowhere": ("document", Broken(document=_points_nowhere)),
    "a word of its own": ("names", Broken(document=lambda d: _schema(d, "MemberItem").update(
        user_id={"type": "string"}))),
    "another server's credential let in": (
        "caller", Broken(middleware=_lets_a_foreign_credential_in)),
    "a stranger told more": ("caller", Broken(middleware=_tells_a_stranger_more)),
    "an address the document does not say": (
        "described", Broken(middleware=_serves_an_old_address)),
    "a route it says and does not serve": ("described", Broken(middleware=_lost_a_route)),
    "a committed document that is old": (
        "described", Broken(committed=lambda d: d["info"].update(version="0"))),
    "an outcome of its own": ("envelope", Broken(
        middleware=_answers(lambda body: body.update(outcome="done")))),
    "an answer without its scope": ("envelope", Broken(middleware=_answers(_drop("scope")))),
    "an instant without an offset": ("envelope", Broken(
        middleware=_answers(lambda body: body.update(when="2026-12-25T10:00:00")))),
    "a payload of another shape": ("envelope", Broken(
        middleware=_answers(lambda body: body["payload"].pop("order")))),
    "unavailable answered as if it were well": ("envelope", Broken(
        middleware=_answers(lambda body: body.update(outcome="unavailable", payload=None)))),
    "a repeat that is done again": ("repeat", Broken(parts={"records": _DoesARepeatAgain})),
    "an identity that takes another effect": (
        "conflict", Broken(parts={"records": _ForgetsWhatItWasFor})),
    "a record read by another caller": ("read-back", Broken(parts={"records": _TellsAnybody})),
    "a kind listed as unsupported and done": ("unsupported", Broken(
        document=lambda d: d["paths"]["/v1/voice/operations"]["post"].update(
            {"x-nora-unsupported": ["say"]}))),
    "a kind refused and not listed": ("unsupported", Broken(
        document=lambda d: d["paths"]["/v1/platform/operations"]["post"].pop(
            "x-nora-unsupported"))),
    # After a restart the run it was made for is an earlier one too.
    "an earlier run's sound played now": (
        "earlier run, restart", Broken(parts={"any_run": True})),
    "no word of which run it is": ("earlier run", Broken(
        document=lambda d: [_schema(d, "Connection").pop("run"),
                            d["components"]["schemas"]["Connection"]["required"].remove("run")])),
    "a room asked for in the address": (
        "platform word", Broken(parts={"more": (ASKED_BY_ADDRESS,)})),
    "a record lost with the process": ("restart", Broken(forgets=True)),
    "health without a part": ("health", Broken(
        parts={"health": measured_health_route(_ill, source="example")})),
}


@pytest.mark.parametrize(("check", "broken"), BROKEN.values(), ids=BROKEN)
async def test_a_server_that_breaks_one_rule_fails_that_check_alone(
    report_on: Any, check: str, broken: Broken,
) -> None:
    report = await report_on(broken)

    assert report.broken == set(check.split(", ")), said(report)
