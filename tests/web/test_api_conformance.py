"""The suite every server of Nora's API is run against passes a tiny bridge built from the shared
base, and each of its checks fails on a server that breaks exactly that rule."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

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
    ReadOutcome,
    ReadRequest,
    ServiceRegistration,
)
from nora.domain.blobs import HeldBlob
from nora.domain.operation_records import Ended
from nora.infra.operation_records import FileOperationRecords
from nora.web.v1 import (
    BlobPayload,
    BlobRef,
    CollectionRoute,
    HealthPart,
    measured_health_route,
)
from nora.web.v1.services import Services, issue_service_credential
from tests.web.api_conformance import (
    File,
    Narrow,
    Report,
    Sample,
    Server,
    examine,
    said,
)
from tests.web.api_part_example import (
    APP,
    FILE,
    LISTENER,
    NORA,
    PUBLISHER,
    MemberItem,
    Platform,
    example_part,
    file_route,
    nothing,
    ok,
)

GOOD, GOOD_RECOGNISER = issue_service_credential()
NARROW, NARROW_RECOGNISER = issue_service_credential()
OTHER, OTHER_RECOGNISER = issue_service_credential()
FOREIGN, _ = issue_service_credential()
OPERATOR, OPERATOR_RECOGNISER = issue_service_credential()
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _services(listener: ServiceRegistration) -> Services:
    return Services([(APP, GOOD_RECOGNISER), (PUBLISHER, OTHER_RECOGNISER),
                     (listener, NARROW_RECOGNISER)],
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
    #: What it takes the narrowly registered service to be registered for.
    listener: ServiceRegistration = LISTENER
    #: The suite is given nothing it can do without.
    bare: bool = False
    #: Nobody can count what it does, or stop and start it.
    unaided: bool = False


@pytest.fixture
def report_on(aiohttp_server: Any, tmp_path: Path) -> Callable[..., Awaitable[Report]]:
    async def _report(broken: Broken) -> Report:
        platform, starts, documents = Platform(), 0, []

        async def _start() -> str:
            nonlocal starts
            starts += 1
            platform.lose()
            kept = tmp_path / str(starts if broken.forgets else 0)
            part = example_part(platform, kept, _services(broken.listener), **(broken.parts or {}))
            if broken.middleware is not None:
                part.app.middlewares.insert(0, broken.middleware)
            if broken.document is not None:
                part.app.middlewares.insert(0, _says(broken.document))
            server = await aiohttp_server(part.app)
            return str(server.make_url(""))

        async def _effects() -> int:
            return len(platform.taken)

        async def _lose() -> None:
            platform.loses_the_next = True

        async def _break() -> None:
            platform.breaks_the_next = True

        address = await _start()
        documents.append(await _document(address))
        if broken.committed is not None:
            broken.committed(documents[0])

        def _new(kind: str, **more: Any) -> dict[str, Any]:
            return {"id": str(uuid4()), "kind": kind, "subject": "room/1", **more}

        server = Server(
            address=address, document=documents[0], credentials={"service": GOOD}, other=OTHER,
            foreign=FOREIGN,
            operations={
                "platform.send": Sample(lambda: _new("send", text="hello"),
                                        lambda body: {**body, "text": "goodbye"}),
                "platform.vote": Sample(lambda: _new("vote", choice=1),
                                        lambda body: {**body, "choice": 2}),
                "voice.say": Sample(lambda: _new("say", text="hello"),
                                    lambda body: {**body, "text": "goodbye"}),
            },
            queries={"platform.members": {"room": "room/1"}},
            narrow=Narrow(NARROW, frozenset({"platform.members"})),
            files={"platform": File("picture", FILE)},
            effects=_effects, restart=_start, lose_the_next_answer=_lose,
            break_the_next_answer=_break, patience=0.5)
        if broken.bare:
            server = replace(server, operations={}, queries={}, narrow=None, files={})
        if broken.unaided:
            server = replace(server, effects=None, restart=None, lose_the_next_answer=None,
                             break_the_next_answer=None)
        return await examine(server)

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


async def test_what_the_suite_is_given_no_means_to_check_is_said(report_on: Any) -> None:
    report = await report_on(Broken(bare=True))

    assert said(report) == []
    assert sorted(report.unchecked) == [
        "GET /v1/platform/blobs/{key}: no sample of a file",
        "POST /v1/platform/operations send: no sample of the operation",
        "POST /v1/platform/operations vote: no sample of the operation",
        "POST /v1/platform/queries members: no sample of a query",
        "POST /v1/voice/operations say: no sample of the operation",
        "registration: no credential of a service that may do less",
    ]


async def test_an_operation_nobody_counts_stops_or_restarts_is_said_too(report_on: Any) -> None:
    report = await report_on(Broken(unaided=True))

    assert said(report) == []
    assert [line.split(": ", 1)[1].split(",")[0] for line in report.unchecked] == 2 * [
        "nobody counts its effects",
        "the suite cannot break the connection to the outside after the effect",
        "the suite cannot start it again",
        "the suite cannot stop it during the effect",
    ]


async def test_a_server_whose_repeat_waits_and_ends_uncertain_with_the_first_is_right(
    report_on: Any,
) -> None:
    report = await report_on(Broken(parts={"records": _WaitsAndGivesUp}))

    assert said(report) == []
    assert report.unchecked == []


# One server for each rule, broken in exactly that.


def _answers(
    change: Callable[[dict[str, Any]], None], path: str = "/v1/platform/queries",
) -> Any:
    """Every successful answer at one address, the members' query, changed on its way out."""
    @web.middleware
    async def _middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        answer = await handler(request)
        if request.path != path or answer.status != 200:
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
        self.ended: dict[tuple[str, ...], str] = {}

    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        body = request.payload
        key = (*request.caller.actor, body.id)
        if self.ended.get(key) == body.text:
            await effect(request)
        answer = await super().submit(request, effect=effect)
        self.ended.setdefault(key, body.text)
        return answer


class _ForgetsWhatItWasFor(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        answer = await super().submit(request, effect=effect)
        if answer.outcome is OperationOutcome.REJECTED:
            return replace(answer, outcome=OperationOutcome.COMPLETE)
        return answer


class _RefusesWithoutAReason(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        answer = await super().submit(request, effect=effect)
        return answer if answer.outcome is not OperationOutcome.REJECTED else replace(
            answer, payload={**answer.payload, "reason": None})


class _RefusesWhatIsUnderWay(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        answer = await super().submit(request, effect=effect)
        return answer if answer.outcome is not OperationOutcome.PENDING else replace(
            answer, outcome=OperationOutcome.REJECTED,
            payload={**answer.payload, "outcome": "rejected", "reason": "operation_conflict"})


class _TakesABreakForAFailure(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        async def _caught(asked: OperationRequest) -> Ended:
            try:
                return await effect(asked)  # type: ignore[no-any-return]
            except ConnectionError:
                return Ended(OperationOutcome.UNAVAILABLE)

        return await super().submit(request, effect=_caught)


class _ReadsNothingOfWhatIsUncertain(FileOperationRecords):
    async def get(self, request: ReadRequest) -> Read[Any]:
        read = await super().get(request)
        return nothing() if (read.payload or {}).get("outcome") == "uncertain" else read


class _WaitsAndGivesUp(FileOperationRecords):
    """One at a time, each for as long as this server gives the platform."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._one = asyncio.Lock()

    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        async def _in_time(asked: OperationRequest) -> Ended:
            async with asyncio.timeout(0.1):
                return await effect(asked)  # type: ignore[no-any-return]

        async with self._one:
            return await super().submit(request, effect=_in_time)


class _TellsAnybody(FileOperationRecords):
    async def get(self, request: ReadRequest) -> Read[Any]:
        return await super().get(replace(
            request, caller=Caller(kind=CallerKind.SERVICE, service=APP)))


def _always(outcome: OperationOutcome) -> type[FileOperationRecords]:
    """A record of operations that end so and never reach the platform."""
    class _Records(FileOperationRecords):
        async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
            async def _nothing(_request: OperationRequest) -> Ended:
                return Ended(outcome)

            return await super().submit(request, effect=_nothing)

    return _Records


class _NeverSaysTheEnd(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        answer = await super().submit(request, effect=effect)
        return replace(answer, outcome=OperationOutcome.PENDING,
                       payload={**answer.payload, "outcome": "pending"})

    async def get(self, request: ReadRequest) -> Read[Any]:
        read = await super().get(request)
        return read if read.payload is None else replace(
            read, payload={**read.payload, "outcome": "pending"})


class _WritesItDownAfterwards(FileOperationRecords):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._one = asyncio.Lock()

    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        async with self._one:
            held = await self.get(ReadRequest(caller=request.caller, item_id=request.payload.id))
            ended = (Ended(OperationOutcome.UNCERTAIN) if held.outcome is ReadOutcome.OK
                     else await effect(request))

            async def _done(_request: OperationRequest) -> Ended:
                return ended

            return await super().submit(request, effect=_done)


class _ReadsBackOnlyThisProcess(FileOperationRecords):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._here: set[str] = set()

    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        self._here.add(request.payload.id)
        return await super().submit(request, effect=effect)

    async def get(self, request: ReadRequest) -> Read[Any]:
        return await super().get(request) if request.item_id in self._here else nothing()


class _OneIdentityForAll(FileOperationRecords):
    async def submit(self, request: OperationRequest, *, effect: Any) -> OperationAnswer[Any]:
        return await super().submit(replace(
            request, caller=Caller(kind=CallerKind.SERVICE, service=APP)), effect=effect)


@web.middleware
async def _gives_the_whole_for_a_part(request: web.Request, handler: Handler) -> web.StreamResponse:
    if "Range" in request.headers:
        return web.Response(body=FILE, headers={"ETag": f'"{sha256(FILE).hexdigest()}"'})
    return await handler(request)


@web.middleware
async def _never_says_unchanged(request: web.Request, handler: Handler) -> web.StreamResponse:
    if "If-None-Match" in request.headers:
        return web.Response(body=FILE, headers={"ETag": f'"{sha256(FILE).hexdigest()}"'})
    return await handler(request)


async def _another_file(_caller: Caller, key: str) -> Read[BlobPayload]:
    return ok(BlobPayload(media_type="image/png", content=HeldBlob(b"other", "0" * 64))) \
        if key == "picture" else nothing()


async def _takes_anything(
    _caller: Caller, key: UUID, sha256: str, pieces: AsyncIterator[bytes],
) -> Read[BlobRef]:
    size = sum([len(piece) async for piece in pieces])
    return ok(BlobRef(key=str(key), hash=sha256, media_type="image/png", size=size))


def _loses_the_rest(body: dict[str, Any]) -> None:
    if len(body["payload"]["items"]) == 1:
        body["payload"]["next_cursor"] = None


def _more_than_asked(body: dict[str, Any]) -> None:
    if len(body["payload"]["items"]) == 1:
        body["payload"]["items"] *= 2


def _writes_a_body_in_place(document: dict[str, Any]) -> None:
    body = document["paths"]["/v1/voice/operations"]["post"]["requestBody"]["content"][
        "application/json"]
    body["schema"] = document["components"]["schemas"][body["schema"]["$ref"].rsplit("/", 1)[1]]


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
    summary="List the rooms there are.",
    item_type=MemberItem, callers=NORA, list_handler=_rooms, query_type=_RoomInTheAddress)


BROKEN: dict[str, tuple[str, Broken]] = {
    "a body written in place": ("document", Broken(document=_writes_a_body_in_place)),
    "a reference that leads nowhere": ("document", Broken(document=_points_nowhere)),
    "a word of its own": ("names", Broken(document=lambda d: _schema(d, "MemberItem").update(
        user_id={"type": "string"}))),
    "another server's credential let in": (
        "caller", Broken(middleware=_lets_a_foreign_credential_in)),
    "a stranger told more": ("caller", Broken(middleware=_tells_a_stranger_more)),
    "an address the document does not say": (
        "described", Broken(middleware=_serves_an_old_address)),
    # It is the route that tells the run.
    "a route it says and does not serve": (
        "described, earlier run", Broken(middleware=_lost_a_route)),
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
    "every collection open to a service of one": (
        "registration", Broken(listener=replace(LISTENER, collections=None))),
    "a query that does not ask which collection": ("registration", Broken(
        listener=replace(LISTENER, collections=frozenset({"platform.blobs"})))),
    "a kind open to a service of none": (
        "registration", Broken(listener=replace(LISTENER, kinds=frozenset({"platform.send"})))),
    "what a list names and no id finds": ("item", Broken(middleware=_answers(
        lambda body: body.update(outcome="nothing_found", payload=None),
        "/v1/voice/connections/voice"))),
    "a cursor that loses the rest": ("paging", Broken(middleware=_answers(_loses_the_rest))),
    "a page larger than asked": ("paging", Broken(middleware=_answers(_more_than_asked))),
    "the bytes of another file": ("bytes", Broken(parts={"blobs": (file_route(_another_file),)})),
    "a file whose bytes nobody checked": (
        "upload", Broken(parts={"blobs": (file_route(take=_takes_anything),)})),
    "the whole file for a part of it": (
        "bytes", Broken(middleware=_gives_the_whole_for_a_part)),
    "a file sent again to who holds it": ("bytes", Broken(middleware=_never_says_unchanged)),
    "complete, and nothing was done": (
        "done", Broken(parts={"records": _always(OperationOutcome.COMPLETE)})),
    "everything refused": ("done", Broken(parts={"records": _always(OperationOutcome.REJECTED)})),
    "pending for ever": ("done", Broken(parts={"records": _NeverSaysTheEnd})),
    "an identity written down after the effect": (
        "stopped, broken off", Broken(parts={"records": _WritesItDownAfterwards})),
    "a record that no later process reads back": (
        "restart", Broken(parts={"records": _ReadsBackOnlyThisProcess})),
    "an identity one caller takes from another": (
        "another caller", Broken(parts={"records": _OneIdentityForAll})),
    "a repeat refused while the first is under way": (
        "repeat", Broken(parts={"records": _RefusesWhatIsUnderWay})),
    "a connection broken after the effect, told as a failure": (
        "broken off", Broken(parts={"records": _TakesABreakForAFailure})),
    "an uncertain end that is read back as nothing": (
        "broken off, stopped", Broken(parts={"records": _ReadsNothingOfWhatIsUncertain})),
    "a conflict without its reason": (
        "conflict", Broken(parts={"records": _RefusesWithoutAReason})),
    "a repeat that is done again": (
        "repeat, broken off", Broken(parts={"records": _DoesARepeatAgain})),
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
        "earlier run, restart, stopped", Broken(parts={"any_run": True})),
    "the word of another run than there is": ("earlier run", Broken(middleware=_answers(
        lambda body: body["payload"]["items"][0].update(run="another"),
        "/v1/voice/connections"))),
    "no word of which run it is": ("earlier run", Broken(
        document=lambda d: [_schema(d, "Connection").pop("run"),
                            d["components"]["schemas"]["Connection"]["required"].remove("run")])),
    "a room asked for in the address": (
        "platform word", Broken(parts={"more": (ASKED_BY_ADDRESS,)})),
    "a record lost with the process": ("restart, stopped", Broken(forgets=True)),
    "health without a part": ("health", Broken(
        parts={"health": measured_health_route(_ill, source="example")})),
}


@pytest.mark.parametrize(("check", "broken"), BROKEN.values(), ids=BROKEN)
async def test_a_server_that_breaks_one_rule_fails_that_check_alone(
    report_on: Any, check: str, broken: Broken,
) -> None:
    report = await report_on(broken)

    assert report.broken == set(check.split(", ")), said(report)
