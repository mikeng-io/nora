"""One suite for every server of Nora's API, in whatever language it is written
(docs/design/api/README.md «One standard, many servers»).

`examine` is given a server by its address, its credentials and its committed contract document,
and speaks nothing but HTTP to it. It says what breaks the conventions, and what it had no means to
check: that list is never a pass. It really sends the operations it is given samples of.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import uuid4

import aiohttp
from jsonschema import Draft202012Validator, SchemaError

from nora.web.v1.services import issue_service_credential
from tests.web.api_names import DESIGN, design_outcomes, faults

Json = dict[str, Any]
Entry = Mapping[str, Any]

READ_OUTCOMES, OPERATION_OUTCOMES = design_outcomes((DESIGN / "conventions.md").read_text())
_PARTS = {"outcome", "payload", "when", "from", "scope", "trace"}
_NOT_DONE_OR_UNKNOWN = {"unavailable", "uncertain"}
_READS = {"list", "item", "sub_list", "sub_item", "operation_record", "blob"}
_METHODS = ("get", "post", "put", "patch", "delete")
#: What is read there is named by the platform's own word, which no address may hold.
_PLATFORM_CONTRACTS = {"platform", "sources"}
_NO_PLATFORM_WORD = {"cursor", "limit", "since", "until", "date", "state"}
_EARLIER_RUN = "a-run-that-has-ended"
_PENDING_TRIES = 50


@dataclass(frozen=True)
class Sample:
    """An operation of one kind the suite may send: a whole body under an identity of its own each
    time, and the same identity with another effect."""

    fresh: Callable[[], Json]
    changed: Callable[[Json], Json]


@dataclass(frozen=True)
class Server:
    """The server under examination, and what its tests can do to it."""

    address: str
    document: Mapping[str, Any]
    #: By caller kind, a credential registered here for everything the document describes.
    credentials: Mapping[str, str]
    #: Another caller's, registered for the same, and one that is good at another server only.
    other: str
    foreign: str
    #: By `contract.kind`.
    operations: Mapping[str, Sample] = field(default_factory=dict)
    #: By `contract/collection`, the body of a query without its `collection`.
    queries: Mapping[str, Json] = field(default_factory=dict)
    #: How many effects it has had so far, told by whatever stands in for the outside.
    effects: Callable[[], Awaitable[int]] | None = None
    #: Ends the process and starts it over what it keeps; the address it then has.
    restart: Callable[[], Awaitable[str]] | None = None


@dataclass
class Report:
    """What breaks which check, and what could not be checked."""

    faults: list[tuple[str, str]] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)

    @property
    def broken(self) -> set[str]:
        """The checks that found a fault."""
        return {check for check, _ in self.faults}


async def examine(server: Server) -> Report:
    """Hold `server` to every check there is."""
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
        examination = _Examination(server, session)
        await examination.run()
        return examination.report


class _Examination:
    def __init__(self, server: Server, session: aiohttp.ClientSession) -> None:
        self._server, self._session, self._address = server, session, server.address
        self._document = server.document
        self._schemas: Mapping[str, Json] = server.document["components"]["schemas"]
        self.report = Report()

    def _fault(self, check: str, where: str, what: str) -> None:
        self.report.faults.append((check, f"{where}: {what}"))

    def _unchecked(self, where: str, what: str) -> None:
        self.report.unchecked.append(f"{where}: {what}")

    async def run(self) -> None:
        self._valid()
        for fault in faults(self._document, part=True):
            self._fault("names", "document", fault)
        await self._served_document()
        await self._who_asks()
        await self._undescribed()
        self._platform_words()
        for where, path, entry in self._entries("x-nora-kind"):
            await self._route(where, path, entry)
        await self._health()

    # Asking.

    def _entries(self, having: str = "responses") -> Iterator[tuple[str, str, Entry]]:
        for path, methods in self._document["paths"].items():
            for method, entry in methods.items():
                if having in entry:
                    yield f"{method.upper()} {path}", path, entry

    async def _ask(
        self, method: str, path: str, credential: str | None, body: Json | None = None,
    ) -> tuple[int, Any]:
        headers = {} if credential is None else {"Authorization": f"Bearer {credential}"}
        async with self._session.request(
            method, self._address.rstrip("/") + path, headers=headers, json=body,
            allow_redirects=False,
        ) as answer:
            raw = await answer.read()
            try:
                return answer.status, json.loads(raw)
            except ValueError:
                return answer.status, None

    def _credential(self, entry: Entry) -> str | None:
        return next((self._server.credentials[kind] for kind in entry.get("x-nora-callers", ())
                     if kind in self._server.credentials), None)

    async def _effects(self) -> int:
        return 0 if self._server.effects is None else await self._server.effects()

    # The document.

    def _valid(self) -> None:
        """An OpenAPI 3.1 document whose schemas are schemas and whose references lead somewhere."""
        if not str(self._document.get("openapi", "")).startswith("3.1."):
            self._fault("document", "openapi", "it is an OpenAPI 3.1 document")
        for name in sorted(set(re.findall(
                r'"#/components/schemas/([^"]+)"', json.dumps(self._document)))):
            if name not in self._schemas:
                self._fault("document", name, "it is pointed at and not there")
        for name, schema in self._schemas.items():
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                self._fault("document", name, f"it is no JSON schema: {exc.message}")
        named: set[str] = set()
        for where, path, entry in self._entries():
            if (name := entry.get("operationId")) is None or name in named:
                self._fault("document", where, "each route has an `operationId` of its own")
            named.add(str(name))
            told = {p["name"] for p in entry.get("parameters", ()) if p["in"] == "path"}
            if told != set(re.findall(r"\{([^}]+)\}", path)):
                self._fault("document", where, "each part of its path is a parameter")
            if set(entry.get("x-nora-unsupported", ())) - set(
                    entry.get("x-nora-operation-kinds", ())):
                self._fault("document", where, "a kind that is unsupported is described as well")

    async def _served_document(self) -> None:
        credential = next(iter(self._server.credentials.values()))
        status, served = await self._ask("GET", "/v1/contract", credential)
        if status != 200 or served != self._document:
            self._fault("described", "GET /v1/contract", "it serves the document that is committed")

    async def _undescribed(self) -> None:
        """Nothing is served that the document does not say."""
        credential = next(iter(self._server.credentials.values()))
        contracts = {path.split("/")[2] for path in self._document["paths"]}
        for path in ["/v1/nothing-of-the-kind",
                     *(f"/v1/{name}/nothing-of-the-kind" for name in sorted(contracts))]:
            if (await self._ask("GET", path, credential))[0] != 404:
                self._fault("described", path, "what does not exist is 404")
        for path, methods in self._document["paths"].items():
            for method in set(_METHODS) - set(methods):
                status, _ = await self._ask(method.upper(), _filled(path), credential)
                if status not in (404, 405):
                    self._fault("described", f"{method.upper()} {path}",
                                f"it answers {status} and is not in the document")

    # Who asks.

    async def _who_asks(self) -> None:
        strangers = {"nobody": None, "an unknown credential": issue_service_credential()[0],
                     "a credential of another server": self._server.foreign}
        for where, path, _entry in self._entries():
            for who, credential in strangers.items():
                method = where.split(" ", 1)[0]
                body = None if method == "GET" else {}
                answer = await self._ask(method, _filled(path), credential, body)
                if answer != (401, {"error": "unauthorized"}):
                    self._fault("caller", where, f"{who} is told only that it is not signed in, "
                                                 f"and was answered {answer[0]}")

    def _platform_words(self) -> None:
        """A platform's own word for a thing is asked for in a query's body, never in an address."""
        for where, path, entry in self._entries("x-nora-kind"):
            if path.split("/")[2] not in _PLATFORM_CONTRACTS or entry["x-nora-kind"] in (
                    "operation", "operation_record", "query", "blob"):
                continue
            words = {p["name"] for p in entry.get("parameters", ())} - _NO_PLATFORM_WORD
            if words:
                self._fault("platform word", where, f"ask for `{min(words)}` with a query: an "
                                                    "address is logged")

    # The routes.

    def _fits(self, where: str, entry: Entry, answer: tuple[int, Any]) -> bool:
        """The answer has a status its route declares, the envelope, and a closed outcome."""
        status, body = answer
        content = entry["responses"].get(str(status), {}).get("content", {})
        if status == 400 or "application/json" not in content:
            self._fault("described", where, f"{status} is no answer it declares for this")
            return False
        schema = {**content["application/json"]["schema"],
                  "components": self._document["components"]}
        if not isinstance(body, dict) or set(body) != _PARTS:
            self._fault("envelope", where, "an answer has an outcome, a payload, when, from, its "
                                           "scope and the trace")
            return False
        allowed = OPERATION_OUTCOMES if entry["x-nora-kind"] == "operation" else READ_OUTCOMES
        if body["outcome"] not in allowed:
            self._fault("envelope", where, f"`{body['outcome']}` is no outcome")
            return False
        if (status == 503) != (body["outcome"] in _NOT_DONE_OR_UNKNOWN):
            self._fault("envelope", where, f"`{body['outcome']}` is not answered {status}")
        try:
            aware = datetime.fromisoformat(body["when"]).tzinfo is not None
        except (TypeError, ValueError):
            aware = False
        if not aware:
            self._fault("envelope", where, "`when` is an instant with its offset")
        for error in Draft202012Validator(schema).iter_errors(body):
            self._fault("envelope", where, f"it is not as declared: {error.message[:200]}")
        return True

    async def _route(self, where: str, path: str, entry: Entry) -> None:
        kind, credential = entry["x-nora-kind"], self._credential(entry)
        if credential is None:
            self._unchecked(where, "no credential of a caller it admits")
        elif kind == "operation":
            await self._operations(where, path, entry, credential)
        elif kind == "query":
            await self._queries(where, path, entry, credential)
        elif kind not in _READS:
            self._unchecked(where, f"the suite has no check of `{kind}`")
        elif any(p.get("required") for p in entry.get("parameters", ()) if p["in"] == "query"):
            self._unchecked(where, "it needs a filter")
        else:
            answer = await self._ask("GET", _filled(path), credential)
            if self._fits(where, entry, answer) and "{" in path \
                    and answer[1]["outcome"] not in ("nothing_found", "unavailable"):
                self._fault("envelope", where, "what does not exist is nothing found")

    async def _queries(self, where: str, path: str, entry: Entry, credential: str) -> None:
        for collection in entry["x-nora-collections"]:
            body = self._server.queries.get(f"{entry['x-nora-contract']}/{collection}")
            if body is None:
                self._unchecked(f"{where} {collection}", "no sample of a query")
                continue
            self._fits(f"{where} {collection}", entry, await self._ask(
                "POST", path, credential, {"collection": collection, **body}))

    async def _health(self) -> None:
        """A process answers for itself, with at least one part."""
        path = "/v1/system/health"
        entry = self._document["paths"].get(path, {}).get("get")
        credential = None if entry is None else self._credential(entry)
        if entry is None or credential is None:
            self._fault("health", path, "every process serves its own to a caller it admits")
            return
        _, body = await self._ask("GET", path, credential)
        items = ((body or {}).get("payload") or {}).get("items") or []
        if not items or any(item.get("state") not in ("ok", "degraded", "unavailable")
                            for item in items):
            self._fault("health", path, "it names its parts, each ok, degraded or unavailable")

    # Operations.

    async def _operations(self, where: str, path: str, entry: Entry, credential: str) -> None:
        for kind in entry["x-nora-operation-kinds"]:
            here = f"{where} {kind}"
            sample = self._server.operations.get(f"{entry['x-nora-contract']}.{kind}")
            if sample is None:
                self._unchecked(here, "no sample of the operation")
                continue
            ask = _Operation(self, here, path, entry, credential)
            if kind in entry.get("x-nora-unsupported", ()):
                await self._unsupported(ask, sample)
                continue
            if self._server.effects is None:
                self._unchecked(here, "nobody counts its effects, so one done twice is not seen")
            sent = await self._sent_twice(ask, sample)
            if sent is None:
                continue
            await self._another_effect(ask, sample, *sent)
            await self._read_back(ask, *sent)
            bound = self._names_a_run(entry, kind)
            if bound:
                await self._earlier_run(ask, sample, entry)
            await self._after_a_restart(ask, bound, *sent)

    async def _unsupported(self, ask: _Operation, sample: Sample) -> None:
        before = await self._effects()
        answer = await ask.send(sample.fresh())
        if answer is not None and (
                answer["outcome"] != "unsupported" or await self._effects() != before):
            self._fault("unsupported", ask.where, "the document lists it as unsupported, so it is "
                                                  "answered `unsupported` and does nothing")

    async def _sent_twice(self, ask: _Operation, sample: Sample) -> tuple[Json, Json] | None:
        """An identity sent again, later and at the same time, is one operation."""
        body, before = sample.fresh(), await self._effects()
        first = await ask.send(body)
        if first is None:
            return None
        if first["outcome"] == "unsupported":
            self._fault("unsupported", ask.where, "say in the document that it is not offered")
            return None
        if await ask.send(body) != first:
            self._fault("repeat", ask.where, "the same identity gives the same record")
        done = await self._effects() - before
        if done > 1:
            self._fault("repeat", ask.where, f"one identity sent twice was done {done} times")
        both, before = sample.fresh(), await self._effects()
        await asyncio.gather(ask.send(both), ask.send(both))
        if (done := await self._effects() - before) > 1:
            self._fault("repeat", ask.where, f"one sent twice at once was done {done} times")
        return body, first

    async def _another_effect(
        self, ask: _Operation, sample: Sample, body: Json, first: Json,
    ) -> None:
        before = await self._effects()
        refused = await ask.send(sample.changed(body))
        if refused is not None and (
                refused["outcome"] != "rejected" or await self._effects() != before
                or await ask.send(body) != first):
            self._fault("conflict", ask.where, "the same identity with another effect is "
                                               "`rejected` and changes nothing")

    async def _read_back(self, ask: _Operation, body: Json, first: Json) -> None:
        own = await ask.read(body["id"])
        if own is None or own["outcome"] != "ok" or own["payload"].get(
                "outcome", first["outcome"]) != first["outcome"]:
            self._fault("read-back", ask.where, "whoever sent it reads how it ended")
        unknown = await ask.read(str(uuid4()))
        others = await ask.read(body["id"], self._server.other)
        if others is None or others["outcome"] != "nothing_found" or unknown != others:
            self._fault("read-back", ask.where, "another caller finds nothing, exactly as of an "
                                                "identity nobody sent")

    def _names_a_run(self, entry: Entry, kind: str) -> bool:
        body = entry["requestBody"]["content"]["application/json"]["schema"]
        for form in body.get("oneOf", [body]):
            schema = self._schemas[form["$ref"].rsplit("/", 1)[1]]
            if schema["properties"]["kind"].get("const") == kind:
                return "run" in schema.get("required", ())
        return False

    async def _earlier_run(self, ask: _Operation, sample: Sample, entry: Entry) -> None:
        """One made for a run that has ended may have been done by it, and is not done now."""
        before = await self._effects()
        answer = await ask.send({**sample.fresh(), "run": _EARLIER_RUN})
        if answer is not None and (
                answer["outcome"] != "uncertain" or await self._effects() != before):
            self._fault("earlier run", ask.where, "one made for an earlier run is `uncertain` and "
                                                  "has no effect")
        told = json.dumps([
            self._schemas[name] for name in self._reached(entry["x-nora-contract"])])
        if '"run"' not in told:
            self._fault("earlier run", ask.where, "a collection of its contract tells the `run` "
                                                  "there is now, or nobody can name it")

    def _reached(self, contract: str) -> set[str]:
        """The shapes the lists of a contract answer with, however deep."""
        waiting = [json.dumps(entry["responses"]["200"]) for _, _, entry in
                   self._entries("x-nora-kind") if entry.get("x-nora-contract") == contract
                   and entry["x-nora-kind"] in ("list", "query")]
        found: set[str] = set()
        while waiting:
            for name in re.findall(r"#/components/schemas/([^\"]+)", waiting.pop()):
                if name not in found and name in self._schemas:
                    found.add(name)
                    waiting.append(json.dumps(self._schemas[name]))
        return found

    async def _after_a_restart(
        self, ask: _Operation, bound: bool, body: Json, first: Json,
    ) -> None:
        if self._server.restart is None:
            self._unchecked(ask.where, "the suite cannot start it again, so what it still knows "
                                       "after that is not seen")
            return
        before = await self._effects()
        self._address = await self._server.restart()
        again = await ask.send(body)
        right = again == first or (
            bound and again is not None and again["outcome"] == "uncertain")
        if not right or await self._effects() != before:
            self._fault("restart", ask.where, "one sent again after a restart is not done again, "
                                              "and is answered as its record stands")


@dataclass(frozen=True)
class _Operation:
    """One kind, sent and read back as its caller; what differs each time is left out."""

    examination: _Examination
    where: str
    path: str
    entry: Entry
    credential: str

    async def send(self, body: Json) -> Json | None:
        """How it ended; one that is pending is read back until it has, for a few seconds."""
        answer = await self.examination._ask("POST", self.path, self.credential, body)
        if not self.examination._fits(self.where, self.entry, answer):
            return None
        said = _standing(answer[1])
        for _ in range(_PENDING_TRIES):
            if said["outcome"] != "pending":
                break
            await asyncio.sleep(0.1)
            record = (await self.read(body["id"]) or {}).get("payload") or {}
            if record.get("outcome", "pending") != "pending":
                said = {"outcome": record["outcome"], "payload": record}
        return said

    async def read(self, identity: str, credential: str | None = None) -> Json | None:
        entry = self.examination._document["paths"][f"{self.path}/{{id}}"]["get"]
        answer = await self.examination._ask(
            "GET", f"{self.path}/{identity}", credential or self.credential)
        if not self.examination._fits(f"GET {self.path}/{{id}}", entry, answer):
            return None
        return _standing(answer[1])


def _standing(body: Json) -> Json:
    return {"outcome": body["outcome"], "payload": body["payload"]}


def _filled(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "nothing-of-the-kind", path)


def said(report: Report) -> Sequence[str]:
    """Each fault as one line, for an assertion to show."""
    return [f"[{check}] {what}" for check, what in report.faults]
