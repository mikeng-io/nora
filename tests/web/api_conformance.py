"""One suite for every server of Nora's API, in whatever language it is written
(docs/design/api/README.md «One standard, many servers»).

`examine` is given a server by its address, its credentials and its committed contract document,
and speaks nothing but HTTP to it. It says what breaks the conventions, and what it had no means to
check: that list is never a pass. It really sends the operations it is given samples of.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlencode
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
_NOT_FOUND = (404, {"error": "not_found"})
_MOST_PAGES = 200


@dataclass(frozen=True)
class Sample:
    """An operation of one kind the suite may send, which this server can do: a whole body under an
    identity of its own each time, and the same identity with another effect. A `run` is left out:
    the suite takes it from the server's own collection, as any caller has to."""

    fresh: Callable[[], Json]
    changed: Callable[[Json], Json]
    #: Why two callers never mint one identity of this kind, where the caller does not choose it.
    not_chosen: str | None = None


@dataclass(frozen=True)
class Narrow:
    """A service registered for the same contracts, for no kind, and for these collections alone,
    each a `contract.collection`."""

    credential: str
    reads: frozenset[str] = frozenset()


@dataclass(frozen=True)
class File:
    """A file the server holds: the key it is read under, and its bytes, two at least."""

    key: str
    content: bytes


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
    #: By `contract.collection`, the body of a query without its `collection`.
    queries: Mapping[str, Json] = field(default_factory=dict)
    narrow: Narrow | None = None
    #: By contract.
    files: Mapping[str, File] = field(default_factory=dict)
    #: How many effects it has had so far, told by whatever stands in for the outside.
    effects: Callable[[], Awaitable[int]] | None = None
    #: Ends the process and starts it over what it keeps; the address it then has.
    restart: Callable[[], Awaitable[str]] | None = None
    #: The next effect happens, and the process ends before it hears so.
    lose_the_next_answer: Callable[[], Awaitable[None]] | None = None
    #: The next effect happens, and the outside breaks the connection instead of saying so.
    break_the_next_answer: Callable[[], Awaitable[None]] | None = None
    #: Seconds an operation may stay `pending`, and an effect may take to happen.
    patience: float = 5.0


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
        await self._narrow_registration()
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

    def _body_forms(self, entry: Entry) -> list[Json]:
        """What its body may be, one for each kind or collection; none where it is no JSON."""
        content = entry.get("requestBody", {}).get("content", {}).get("application/json")
        return [] if content is None else content["schema"].get("oneOf", [content["schema"]])

    def _body_of(self, entry: Entry, word: str, said: str) -> Json:
        """The shape of the body whose `word`, a kind or a collection, is `said`."""
        for form in self._body_forms(entry):
            shape = self._schemas.get(form.get("$ref", "").rsplit("/", 1)[-1], form)
            if shape.get("properties", {}).get(word, {}).get("const") == said:
                return shape
        return {}

    def _bound(self, entry: Entry, kind: str) -> bool:
        """Whether an operation of `kind` is made for one run of the process."""
        return "run" in self._body_of(entry, "kind", kind).get("required", ())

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
            if any("$ref" not in form for form in self._body_forms(entry)):
                self._fault("document", where, "each body it takes is a shape with a name")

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
                body: Json | None = None if method == "GET" else {}
                answer = await self._ask(method, _filled(path), credential, body)
                if answer != (401, {"error": "unauthorized"}):
                    self._fault("caller", where, f"{who} is told only that it is not signed in, "
                                                 f"and was answered {answer[0]}")

    async def _narrow_registration(self) -> None:
        """A service reaches what it is registered for, and the rest does not exist for it."""
        narrow, before = self._server.narrow, await self._effects()
        if narrow is None:
            self._unchecked("registration", "no credential of a service that may do less")
            return
        for where, path, entry in self._entries("x-nora-kind"):
            kind, contract = entry["x-nora-kind"], entry.get("x-nora-contract")
            if "service" not in entry.get("x-nora-callers", ()):
                continue
            asked: list[tuple[str, bool, Json | None]] = []
            if kind == "operation":
                asked = [(name, False, sample.fresh() | (
                             {"run": _EARLIER_RUN} if self._bound(entry, name) else {}))
                         for name in entry["x-nora-operation-kinds"]
                         if (sample := self._server.operations.get(f"{contract}.{name}"))]
            elif kind == "query":
                asked = [(name, f"{contract}.{name}" in narrow.reads, {"collection": name, **body})
                         for name in entry["x-nora-collections"]
                         if (body := self._server.queries.get(f"{contract}.{name}")) is not None]
            elif kind in _READS - {"operation_record"}:
                collection = path.split("/")[3]
                asked = [(collection, f"{contract}.{collection}" in narrow.reads, None)]
            for name, allowed, body in asked:
                answer = await self._ask(
                    where.split(" ", 1)[0], _filled(path), narrow.credential, body)
                if (answer == _NOT_FOUND) is allowed or answer[0] == 401:
                    self._fault("registration", f"{where} {name}", "a service is answered within "
                                "its registration, and as if the rest were not there")
        if await self._effects() != before:
            self._fault("registration", "operations", "a kind it is not registered for was done")

    def _platform_words(self) -> None:
        """A platform's own word for a thing is asked for in a query's body, never in an address."""
        for where, path, entry in self._entries("x-nora-kind"):
            if path.split("/")[2] not in _PLATFORM_CONTRACTS or entry["x-nora-kind"] in (
                    "operation", "operation_record", "query", "blob", "upload"):
                continue
            words = {p["name"] for p in entry.get("parameters", ())
                     if p["in"] in ("path", "query")} - _NO_PLATFORM_WORD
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
        elif kind == "upload":
            await self._upload(where, path, entry, credential)
        elif kind not in _READS:
            self._unchecked(where, f"the suite has no check of `{kind}`")
        else:
            await self._read(where, path, entry, credential)

    async def _read(self, where: str, path: str, entry: Entry, credential: str) -> None:
        asked = {p["name"]: p for p in entry.get("parameters", ()) if p["in"] == "query"}
        if any(p.get("required") for p in asked.values()):
            self._unchecked(where, "it needs a filter")
            return
        if filters := sorted(set(asked) - {"cursor", "limit"}):
            self._unchecked(where, f"its filters are not tried: {', '.join(filters)}")
        answer = await self._ask("GET", _filled(path), credential)
        if not self._fits(where, entry, answer):
            return
        if "{" in path:
            if answer[1]["outcome"] not in ("nothing_found", "unavailable"):
                self._fault("envelope", where, "what does not exist is nothing found")
            if entry["x-nora-kind"] in ("sub_list", "sub_item"):
                self._unchecked(where, "it is asked for only below something that does not exist")
            elif entry["x-nora-kind"] == "blob":
                await self._bytes(where, path, entry, credential)
            return
        if "cursor" in asked:
            await self._pages(where, asked["limit"]["schema"]["maximum"], lambda page: self._ask(
                "GET", f"{path}?{urlencode(page)}", credential))
        if f"{path}/{{id}}" in self._document["paths"]:
            await self._item(f"{path}/{{id}}", credential, answer[1])

    async def _item(self, path: str, credential: str, listed: Json) -> None:
        """What a list names is read by its id."""
        where, entry = f"GET {path}", self._document["paths"][path]["get"]
        items = (listed["payload"] or {}).get("items") or []
        if not items:
            self._unchecked(where, "the list is empty, so nothing is read by its id")
            return
        named = items[0].get("id")
        answer = await self._ask("GET", path.replace("{id}", str(named)), credential)
        if self._fits(where, entry, answer) and (
                (answer[1]["payload"] or {}).get("id", named) != named
                or answer[1]["outcome"] != "ok"):
            self._fault("item", where, "what the list names is found by its id")

    async def _bytes(self, where: str, path: str, entry: Entry, credential: str) -> None:
        """A file is its own bytes, whole or in part, under a hash nobody is sent it again for."""
        file = self._server.files.get(entry["x-nora-contract"])
        if file is None:
            self._unchecked(where, "no sample of a file")
            return
        address = self._address.rstrip("/") + re.sub(r"\{[^}]+\}", file.key, path)
        digest = hashlib.sha256(file.content).hexdigest()
        given = ""
        for asked, status, wanted in ((None, 200, file.content),
                                      ("Range", 206, file.content[1:2]),
                                      ("If-None-Match", 304, b"")):
            headers = {"Authorization": f"Bearer {credential}"}
            if asked is not None:
                headers[asked] = "bytes=1-1" if asked == "Range" else given
            async with self._session.get(address, headers=headers) as answer:
                right = (answer.status, await answer.read()) == (status, wanted)
                given = answer.headers.get("ETag", "")
                if not right or digest not in given:
                    self._fault("bytes", where, "a file is read whole or in part, as it is, with "
                                                "its hash as the ETag, and is 304 to who holds it")

    async def _put(
        self, path: str, credential: str, key: str, content: bytes, digest: bytes | None = None,
    ) -> tuple[int, Any]:
        said = base64.b64encode(digest or hashlib.sha256(content).digest()).decode()
        async with self._session.put(
            self._address.rstrip("/") + re.sub(r"\{[^}]+\}", key, path), data=content, headers={
                "Authorization": f"Bearer {credential}", "Content-Digest": f"sha-256=:{said}:",
                "Content-Type": "application/octet-stream"}) as answer:
            try:
                return answer.status, json.loads(await answer.read())
            except ValueError:
                return answer.status, None

    async def _upload(self, where: str, path: str, entry: Entry, credential: str) -> None:
        """A file is taken in once under its sender's key, and only as the bytes it promised."""
        key, content = str(uuid4()), b"generated bytes of a file"
        first = await self._put(path, credential, key, content)
        if first[0] == 404 and (first[1] or {}).get("outcome") == "nothing_found":
            self._unchecked(where, "it takes no files")
            return
        if not self._fits(where, entry, first):
            return
        again = await self._put(path, credential, key, content)
        other = await self._put(path, credential, key, b"other bytes")
        broken = await self._put(path, credential, str(uuid4()), content,
                                 hashlib.sha256(b"something else").digest())
        if (again[0], (again[1] or {}).get("payload")) != (200, first[1]["payload"]) or (
                first[1]["payload"]["hash"] != hashlib.sha256(content).hexdigest()):
            self._fault("upload", where, "the same bytes under a key again are the same file")
        if other[0] != 409 or broken[0] != 400:
            self._fault("upload", where, "other bytes under a key are refused with 409, and bytes "
                                         "that are not the promised ones with 400")

    async def _pages(
        self, where: str, most: int, ask: Callable[[Json], Awaitable[tuple[int, Any]]],
    ) -> None:
        """Followed one at a time, a collection is what one large page says it is."""
        def _page(answer: tuple[int, Any]) -> tuple[list[Any], str | None]:
            payload = (answer[1] or {}).get("payload") or {}
            return payload.get("items", []), payload.get("next_cursor")

        whole, _ = _page(await ask({"limit": most}))
        if len(whole) < 2:
            self._unchecked(where, "it holds fewer than two, so its pages are not followed")
            return
        walked: list[Any] = []
        page: Json = {"limit": 1}
        for _ in range(_MOST_PAGES):
            items, cursor = _page(await ask(page))
            walked += items
            if len(items) > 1 or cursor is None or len(walked) >= len(whole):
                break
            page = {"limit": 1, "cursor": cursor}
        if walked != whole:
            self._fault("paging", where, "its cursor leads through all of it, once and in order, "
                                         "by no more than `limit` at a time")
        if (await ask({"cursor": "not a cursor"}))[0] != 400:
            self._fault("paging", where, "a cursor it did not give is refused with 400")

    async def _queries(self, where: str, path: str, entry: Entry, credential: str) -> None:
        for collection in entry["x-nora-collections"]:
            here = f"{where} {collection}"
            body = self._server.queries.get(f"{entry['x-nora-contract']}.{collection}")
            if body is None:
                self._unchecked(here, "no sample of a query")
                continue
            sent = {"collection": collection, **body}
            if not self._fits(here, entry, await self._ask("POST", path, credential, sent)):
                continue
            takes = self._body_of(entry, "collection", collection).get("properties", {})
            if "cursor" in takes:
                await self._pages(here, takes["limit"]["maximum"], functools.partial(
                    self._query, path, credential, sent))

    async def _query(
        self, path: str, credential: str, sent: Json, page: Json,
    ) -> tuple[int, Any]:
        return await self._ask("POST", path, credential, {**sent, **page})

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
            ask = _Operation(self, here, path, entry, credential, self._bound(entry, kind))
            if kind in entry.get("x-nora-unsupported", ()):
                await self._unsupported(ask, sample)
                continue
            if self._server.effects is None:
                self._unchecked(here, "nobody counts its effects, so one done twice is not seen")
            sent = await self._sent_twice(ask, sample)
            if sent is None:
                continue
            await self._another_effect(ask, sample, *sent)
            record = await self._read_back(ask, *sent)
            await self._another_caller(ask, sample, sent[0], record)
            if ask.bound:
                await self._earlier_run(ask, sample, entry)
            await self._broken_off(ask, sample)
            await self._after_a_restart(ask, *sent, record)
            await self._stopped_during_it(ask, sample)

    async def _unsupported(self, ask: _Operation, sample: Sample) -> None:
        before = await self._effects()
        answer = await ask.send(await ask.fresh(sample))
        if answer is not None and (
                answer["outcome"] != "unsupported" or await self._effects() != before):
            self._fault("unsupported", ask.where, "the document lists it as unsupported, so it is "
                                                  "answered `unsupported` and does nothing")

    async def _sent_twice(self, ask: _Operation, sample: Sample) -> tuple[Json, Json] | None:
        """An identity sent again, later and at the same time, is one operation."""
        body, before = await ask.fresh(sample), await self._effects()
        first = await ask.send(body)
        if first is None:
            return None
        if first["outcome"] == "unsupported":
            self._fault("unsupported", ask.where, "say in the document that it is not offered")
            return None
        if ask.bound and first["outcome"] == "uncertain":
            self._fault("earlier run", ask.where, "the run its contract's collection tells is the "
                                                  "one there is now, and what names it is done")
            return None
        done = await self._effects() - before
        if first["outcome"] != "complete" or (self._server.effects is not None and done != 1):
            self._fault("done", ask.where, f"what it can do is done once and ends `complete`: it "
                                           f"ended `{first['outcome']}` and was done {done} times")
            return None
        if await ask.send(body) != first:
            self._fault("repeat", ask.where, "the same identity gives the same record")
        done = await self._effects() - before
        if done > 1:
            self._fault("repeat", ask.where, f"one identity sent twice was done {done} times")
        both, before = await ask.fresh(sample), await self._effects()
        answers = await asyncio.gather(ask.send(both), ask.send(both))
        if (done := await self._effects() - before) > 1:
            self._fault("repeat", ask.where, f"one sent twice at once was done {done} times")
        if ended := {a["outcome"] for a in answers if a is not None} - {"complete"}:
            self._fault("repeat", ask.where, f"one sent twice at once is one operation to both, "
                                             f"and one was told `{min(ended)}`")
        return body, first

    async def _another_effect(
        self, ask: _Operation, sample: Sample, body: Json, first: Json,
    ) -> None:
        before = await self._effects()
        refused = await ask.send(sample.changed(body))
        if refused is not None and (
                refused["outcome"] != "rejected" or not (refused["payload"] or {}).get("reason")
                or await self._effects() != before or await ask.send(body) != first):
            self._fault("conflict", ask.where, "the same identity with another effect is "
                                               "`rejected` with a reason, and changes nothing")

    async def _read_back(self, ask: _Operation, body: Json, first: Json) -> Json | None:
        own = await ask.read(body["id"])
        if not _tells(own, first["outcome"]):
            self._fault("read-back", ask.where, "whoever sent it reads how it ended")
        unknown = await ask.read(str(uuid4()))
        others = await ask.read(body["id"], self._server.other)
        if others is None or others["outcome"] != "nothing_found" or unknown != others:
            self._fault("read-back", ask.where, "another caller finds nothing, exactly as of an "
                                                "identity nobody sent")
        return own

    async def _another_caller(
        self, ask: _Operation, sample: Sample, body: Json, record: Json | None,
    ) -> None:
        """The same identity from another caller is another operation."""
        if sample.not_chosen is not None:
            self._unchecked(ask.where, f"one identity from two callers: {sample.not_chosen}")
            return
        before = await self._effects()
        theirs = await ask.send(body, self._server.other)
        counted = self._server.effects is not None
        if theirs is not None and (
                theirs["outcome"] != "complete" or await ask.read(body["id"]) != record
                or (counted and await self._effects() != before + 1)):
            self._fault("another caller", ask.where, "an identity is its caller's alone, and "
                                                     "takes nothing from anybody else's")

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

    async def run_now(self, contract: str, subject: Any) -> str:
        """The run a list or a query of the contract tells now: of `subject`, or the only one."""
        told: dict[Any, str] = {}
        for _, path, entry in self._entries("x-nora-kind"):
            kind, credential = entry["x-nora-kind"], self._credential(entry)
            if entry.get("x-nora-contract") != contract or kind not in ("list", "query"):
                continue
            bodies: list[Json | None] = [None] if kind == "list" else [
                {"collection": name, **body} for name in entry["x-nora-collections"]
                if (body := self._server.queries.get(f"{contract}.{name}")) is not None]
            for body in bodies:
                _, answer = await self._ask(
                    "GET" if body is None else "POST", path, credential, body)
                items = ((answer or {}).get("payload") or {}).get("items") or []
                told |= {item.get("id"): item["run"] for item in items if item.get("run")}
        if subject in told:
            return told[subject]
        if len(runs := set(told.values())) == 1:
            return runs.pop()
        self._fault("earlier run", f"/v1/{contract}", "a collection tells the one `run` there is "
                    f"now of an operation's subject, and {len(runs)} are told (a query needs a "
                    "sample)")
        return _EARLIER_RUN

    async def _broken_off(self, ask: _Operation, sample: Sample) -> None:
        """The outside took it and the connection broke: nobody here can say that it did not."""
        if (break_off := self._server.break_the_next_answer) is None:
            self._unchecked(ask.where, "the suite cannot break the connection to the outside after "
                                       "the effect, so whether that is `uncertain` is not seen")
            return
        body, before = await ask.fresh(sample), await self._effects()
        await break_off()
        told = [(await ask.send(body) or {}).get("outcome") for _ in range(2)]
        # One that asks the outside again may know that it was done.
        if set(told) - {"uncertain", "complete"} or (
                self._server.effects is not None and await self._effects() != before + 1):
            self._fault("broken off", ask.where, "one the outside may have taken is `uncertain`, "
                                                 f"and not done again, and was told {told}")
        if not _tells(await ask.read(body["id"]), told[-1]):
            self._fault("broken off", ask.where, "it is read back as its sender was told")

    async def _after_a_restart(
        self, ask: _Operation, body: Json, first: Json, record: Json | None,
    ) -> None:
        if self._server.restart is None:
            self._unchecked(ask.where, "the suite cannot start it again, so what it still knows "
                                       "after that is not seen")
            return
        before = await self._effects()
        self._address = await self._server.restart()
        # Whoever sent one that is bound to a run sends it again and does not read it back.
        known = ask.bound or await ask.read(body["id"]) == record
        again = await ask.send(body)
        right = again == first or (
            ask.bound and again is not None and again["outcome"] == "uncertain")
        if not known or not right or await self._effects() != before:
            self._fault("restart", ask.where, "one sent again after a restart is not done again, "
                                              "and is answered and read back as it was")

    async def _stopped_during_it(self, ask: _Operation, sample: Sample) -> None:
        """The process ends after the effect and before it could say so."""
        lose, restart = self._server.lose_the_next_answer, self._server.restart
        if lose is None or restart is None or self._server.effects is None:
            self._unchecked(ask.where, "the suite cannot stop it during the effect, so whether "
                                       "the identity was written down first is not seen")
            return
        body, before = await ask.fresh(sample), await self._effects()
        await lose()
        lost = asyncio.create_task(ask.raw(body))
        try:
            async with asyncio.timeout(self._server.patience):
                while await self._effects() == before:  # noqa: ASYNC110 — another process's
                    await asyncio.sleep(0.01)
            await self._sent_while_under_way(ask, body)
            self._address = await restart()
        except TimeoutError:
            self._fault("stopped", ask.where, "the effect it was to be stopped during never came")
            return
        finally:
            lost.cancel()
            with contextlib.suppress(asyncio.CancelledError, aiohttp.ClientError):
                await lost
        again = await ask.send(body)
        if (again or {}).get("outcome") != "uncertain" or await self._effects() != before + 1:
            self._fault("stopped", ask.where, "one begun without an end is `uncertain`, and is not "
                                              "done again: its identity is written down first")
        if again and not ask.bound and not _tells(await ask.read(body["id"]), again["outcome"]):
            self._fault("stopped", ask.where, "it is read back as its sender was told")

    async def _sent_while_under_way(self, ask: _Operation, body: Json) -> None:
        try:
            async with asyncio.timeout(self._server.patience):
                answer = await ask.raw(body)
        except TimeoutError:
            return  # it waits for the first to end, and has said nothing false
        # One that waited may end `uncertain` with the first, when the server gives the outside up.
        if self._fits(ask.where, ask.entry, answer) and answer[1]["outcome"] not in (
                "pending", "uncertain"):
            self._fault("repeat", ask.where, "one sent again while the first is under way is "
                                             "`pending`, or `uncertain` with it, and was told "
                                             f"`{answer[1]['outcome']}`")


@dataclass(frozen=True)
class _Operation:
    """One kind, sent and read back as its caller; what differs each time is left out."""

    examination: _Examination
    where: str
    path: str
    entry: Entry
    credential: str
    #: It names the run of the process it is made for.
    bound: bool

    async def fresh(self, sample: Sample) -> Json:
        """A new one, for the run the server says there is now where it is made for one."""
        body = sample.fresh()
        return body if not self.bound else {**body, "run": await self.examination.run_now(
            self.entry["x-nora-contract"], body.get("subject"))}

    async def raw(self, body: Json, credential: str | None = None) -> tuple[int, Any]:
        """The answer as it came."""
        return await self.examination._ask(
            "POST", self.path, credential or self.credential, body)

    async def send(self, body: Json, credential: str | None = None) -> Json | None:
        """How it ended; one that is pending is read back until it has, for `patience`."""
        answer = await self.raw(body, credential)
        if not self.examination._fits(self.where, self.entry, answer):
            return None
        said = _standing(answer[1])
        until = asyncio.get_running_loop().time() + self.examination._server.patience
        while said["outcome"] == "pending" and asyncio.get_running_loop().time() < until:
            await asyncio.sleep(0.05)
            record = (await self.read(body["id"], credential) or {}).get("payload") or {}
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


def _tells(record: Json | None, outcome: str | None) -> bool:
    """Whether what was read back says that it ended so; a record without a word agrees."""
    return record is not None and record["outcome"] == "ok" and (
        (record["payload"] or {}).get("outcome", outcome) == outcome)


def _filled(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "nothing-of-the-kind", path)


def said(report: Report) -> Sequence[str]:
    """Each fault as one line, for an assertion to show."""
    return [f"[{check}] {what}" for check, what in report.faults]
