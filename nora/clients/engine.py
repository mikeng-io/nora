"""The contract-driven client engine under the command line and the MCP server: it discovers what
the server's contract offers, reads, asks queries, submits operations and reads back their end.
It holds no rule about who may do what: the door it calls decides."""

from __future__ import annotations

import math
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NoReturn, TypeVar
from uuid import UUID, uuid4

from .contract import Collection, Contract, OperationKind
from .transport import (
    DEFAULT_TIMEOUT_SECONDS,
    Reply,
    exchange,
    same_origin_url,
    validated_origin,
)

INVALID_ADDRESS = ("invalid API address; pass an http(s)://host:port address without a path or "
                   "a user name")
CONTRACT_PATH = "/v1/contract"
DEFAULT_WAIT_SECONDS = 30.0
#: How long an operation whose answer was lost is looked for, which may be before it is recorded.
LOST_ANSWER_SECONDS = 5.0
_FIRST_PAUSE_SECONDS = 0.25
_LONGEST_PAUSE_SECONDS = 5.0
_Offered = TypeVar("_Offered")
#: Gives the token to call with, or, given one that was refused, another. Raises CallError.
TokenSource = Callable[[str | None], str]


class CallError(Exception):
    """A call that ended without an answer of the contract. `outcome` is the word of the contract
    nearest to it, or `wrong_use`, `not_signed_in` or `fresh_proof_required`; `body` is what the
    server said, if anything."""

    def __init__(self, outcome: str, why: str, body: Any = None) -> None:
        super().__init__(why)
        self.outcome, self.why, self.body = outcome, why, body


@dataclass(frozen=True)
class Answer:
    """An answer in the contract's own shape, its outcome among its parts. `body` is None, and
    `why` says more, only for an operation whose answer never came."""

    outcome: str
    body: dict[str, Any] | None
    why: str = ""

    @property
    def payload(self) -> Any:
        """The answer's payload, or None."""
        return None if self.body is None else self.body.get("payload")


def new_operation_id() -> str:
    """The identity of one operation, which makes sending it again harmless."""
    return str(uuid4())


class Engine:
    """Calls one server as one caller: `operator` with the operator credential, `person` with a
    sign-in, or `mcp` with an MCP grant. The token is one text, or a source that can renew it."""

    def __init__(
        self, *, base_url: str, token: str | TokenSource, caller: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if validated_origin(base_url) is None:
            raise CallError("wrong_use", INVALID_ADDRESS)
        self._base_url, self._token, self._caller = base_url, token, caller
        self._timeout, self._sleep, self._clock = timeout_seconds, sleep, clock
        self._contract: Contract | None = None

    def _call(self, method: str, path: str, *, json_body: Any = None, query: str = "") -> Reply:
        url = same_origin_url(self._base_url, path)
        if url is None:
            raise CallError("unavailable", "an unsafe path; refusing to send the credential there")
        url += f"?{query}" if query else ""
        source = self._token
        token = source if isinstance(source, str) else source(None)
        reply = exchange(method, url, json_body=json_body, token=token,
                         timeout_seconds=self._timeout)
        if reply.status == 401 and not isinstance(source, str):
            # The door knew nobody by it, so nothing was done and it can be sent once more.
            reply = exchange(method, url, json_body=json_body, token=source(token),
                             timeout_seconds=self._timeout)
        return reply

    def contract(self, *, again: bool = False) -> Contract:
        """What the server offers this caller, read once, or anew when asked `again`."""
        if self._contract is None or again:
            reply = self._call("GET", CONTRACT_PATH)
            said = reply.body if isinstance(reply.body, dict) else {}
            is_one = isinstance(said.get("openapi"), str) and isinstance(said.get("paths"), dict)
            if reply.status != 200 or not is_one:
                # Any other answer comes from something that is no Nora.
                why = reply.why or ("no contract document" if reply.status == 200 else None)
                self._refuse(Reply(reply.status, None, why), "its contract")
            self._contract = Contract(said, caller=self._caller)
        return self._contract

    def collection(self, name: str) -> Collection:
        """The collection of this stable name."""
        return _named(self.contract().collections, name, "collection")

    def operation(self, name: str) -> OperationKind:
        """The operation kind named `contract.kind`."""
        return _named(self.contract().operations, name, "operation")

    def read(
        self, name: str, item_id: str | None = None, filters: Mapping[str, Any] | None = None,
    ) -> Answer:
        """One item, or a page: by the list route where it takes the filters, else by a query."""
        found, asked = self.collection(name), dict(filters or {})
        if item_id is not None:
            if asked:
                raise CallError("wrong_use", "one item takes no filter")
            if found.item_path is None:
                raise CallError("wrong_use", f"{name!r} does not support reading one item")
            reply = self._call("GET", _with_id(found.item_path, item_id))
        elif found.list_path is not None and set(asked) <= set(found.parameters):
            _check_given(name, found.needed_parameters, asked)
            reply = self._call("GET", found.list_path, query=_query_string(asked))
        elif found.query_path is not None and set(asked) <= set(found.query_fields):
            return self.read_by_query(name, asked)
        else:
            ways = [", ".join(sorted(way)) or "no filter" for way in (
                found.parameters if found.list_path else None,
                found.query_fields if found.query_path else None) if way is not None]
            raise CallError("wrong_use", f"{name!r} does not take these filters together; it takes "
                            + "; or, as a query, ".join(ways or ["an item's id alone"]))
        return self._answer(reply, repr(name))

    def read_by_query(self, name: str, filters: Mapping[str, Any]) -> Answer:
        """A page by the collection's query, also where its list takes the same filters: the two
        may mean different things by them."""
        found = self.collection(name)
        if found.query_path is None:
            raise CallError("wrong_use", f"{name!r} takes no query")
        if unknown := set(filters) - set(found.query_fields):
            raise CallError("wrong_use", f"a query of {name!r} has no filter {min(unknown)!r}")
        _check_given(name, found.needed_query_fields, filters)
        return self._answer(self._call("POST", found.query_path, json_body={
            "collection": found.collection, **filters}), repr(name))

    def operate(
        self, name: str, fields: Mapping[str, Any], *, operation_id: str | None = None,
        wait_seconds: float = DEFAULT_WAIT_SECONDS,
    ) -> Answer:
        """Submit one operation and wait, within the bound, until its end is known. An answer that
        was lost is looked for by reading back; nothing is ever sent twice."""
        kind = self.operation(name)
        identity = new_operation_id() if operation_id is None else operation_id
        if not identity.strip():
            raise CallError("wrong_use", "an operation's id must not be blank")
        if not (math.isfinite(wait_seconds) and wait_seconds >= 0):
            raise CallError("wrong_use", "the wait must be a number of seconds, not below zero")
        request = {**fields, "id": identity, "kind": kind.kind}
        _check_fields(kind, request)
        reply = self._call("POST", kind.submit_path, json_body=request)
        if _is_lost(reply):
            said = Answer("uncertain", None, reply.why or f"HTTP {reply.status}")
            if kind.of_one_run:  # a later run has no record of it, which would prove nothing
                return said
        else:
            try:
                said = self._answer(reply, repr(name))
            except CallError as exc:
                if exc.outcome != "nothing_found":
                    raise
                raise CallError("denied", f"{name!r} is not open to this credential",
                                exc.body) from None
        if said.outcome not in ("pending", "uncertain"):
            return said
        return self._follow(kind, request, said, wait_seconds)

    def _follow(
        self, kind: OperationKind, request: Mapping[str, Any], said: Answer, wait_seconds: float,
    ) -> Answer:
        """Read the record back until it has ended or the bound is reached."""
        started, pause = self._clock(), _FIRST_PAUSE_SECONDS
        while True:
            bound = (wait_seconds if said.outcome == "pending"
                     else min(wait_seconds, LOST_ANSWER_SECONDS))
            left = started + bound - self._clock()
            if left <= 0:
                return said
            self._sleep(min(pause, left))
            pause = min(pause * 1.5, _LONGEST_PAUSE_SECONDS)
            try:
                record = self.read_back(kind, str(request["id"]))
            except CallError as exc:  # not recorded yet, or not to be told now: ask again
                said = Answer(said.outcome, said.body, exc.why)
                continue
            if not _is_of(record.payload, request):
                return Answer("uncertain", None, "the record under this id is another operation's")
            if record.outcome != "pending":
                return record
            said = record

    def read_back(self, kind: OperationKind, operation_id: str) -> Answer:
        """What became of an operation, in the shape its submission would have answered with.
        Raises `nothing_found` when there is no such record of this caller's."""
        if kind.record_path is None:
            raise CallError("unavailable", f"{kind.name!r} has no record to read back")
        found = self._answer(self._call("GET", _with_id(kind.record_path, operation_id)),
                             "the operation's record")
        if found.outcome != "ok" or found.body is None:
            raise CallError(found.outcome, f"its record: {found.outcome}", found.body)
        outcome = found.payload.get("outcome") if isinstance(found.payload, dict) else None
        if not isinstance(outcome, str):
            raise CallError("unavailable", "its record names no outcome", found.body)
        return Answer(outcome, {**found.body, "outcome": outcome})

    def _answer(self, reply: Reply, what: str) -> Answer:
        outcome = reply.body.get("outcome") if isinstance(reply.body, dict) else None
        if reply.status in (200, 503) and isinstance(outcome, str):
            return Answer(outcome, reply.body)
        self._refuse(reply, what)

    def _refuse(self, reply: Reply, what: str) -> NoReturn:
        """Raise what an answer outside the contract's own shape means."""
        said = _error_word(reply)
        if reply.status == 401:
            raise CallError("not_signed_in", "the credential was refused", reply.body)
        if said is not None and reply.status == 400:
            raise CallError("wrong_use", f"Nora refused what was sent for {what} as malformed",
                            reply.body)
        if said is not None and reply.status == 413:
            raise CallError("wrong_use", f"what was sent for {what} is too large", reply.body)
        if said is not None and reply.status == 404:
            raise CallError("nothing_found", f"{what} is not available to this credential or "
                                             "does not exist", reply.body)
        if said is not None and reply.status == 403:
            fresh = said == "fresh_proof_required"
            raise CallError("fresh_proof_required" if fresh else "denied",
                            f"{what} needs fresh proof" if fresh else
                            f"{what} was refused ({said})", reply.body)
        why = reply.why or (f"HTTP {reply.status}" if reply.status else "connection failed")
        raise CallError("unavailable", f"no answer about {what} from {self._base_url} ({why})",
                        reply.body)


def _named(offered: Mapping[str, _Offered], name: str, what: str) -> _Offered:
    if name not in offered:
        raise CallError("wrong_use", f"unknown {what} {name!r}; "
                                     f"available: {', '.join(sorted(offered)) or 'none'}")
    return offered[name]


def _error_word(reply: Reply) -> Any:
    """The word by which Nora names a refusal outside the contract's own shape, or None."""
    return reply.body.get("error") if isinstance(reply.body, dict) else None


def _is_lost(reply: Reply) -> bool:
    """Whether a submission may have been taken though no answer of Nora's came back."""
    if not reply.sent or (reply.status is not None and reply.status != 200 and reply.status < 500):
        return False
    said = reply.body if isinstance(reply.body, dict) else {}
    # With this body alone the door could not tell who asked, so it read no operation.
    return not isinstance(said.get("outcome"), str) and said != {"error": "unavailable"}


def _with_id(template: str, item_id: str) -> str:
    if not item_id.strip() or item_id in (".", ".."):
        raise CallError("wrong_use", "an id must not be blank or a dot segment")
    try:
        return template.replace("{id}", urllib.parse.quote(item_id, safe=""))
    except UnicodeEncodeError:
        raise CallError("wrong_use", "an id must be text") from None


def _is_of(record: Any, request: Mapping[str, Any]) -> bool:
    """Whether a record is of what was submitted, as far as it names its kind and subject."""
    def plain(value: Any) -> str:
        try:
            return str(UUID(str(value)))  # one id may be written in several ways
        except ValueError:
            return str(value)

    return all(record.get(name) is None or request.get(name) is None
               or plain(record[name]) == plain(request[name]) for name in ("kind", "subject"))


def _query_string(filters: Mapping[str, Any]) -> str:
    def text(value: Any) -> str:
        return str(value).lower() if isinstance(value, bool) else str(value)

    try:
        return urllib.parse.urlencode([
            (name, text(one)) for name, value in filters.items()
            for one in (value if isinstance(value, list) else [value])])
    except UnicodeEncodeError:
        raise CallError("wrong_use", "a filter must be text") from None


def _check_given(name: str, needed: frozenset[str], given: Mapping[str, Any]) -> None:
    if missing := sorted(needed - set(given)):
        raise CallError("wrong_use", f"{name!r} needs {', '.join(missing)}")


def _check_fields(kind: OperationKind, request: Mapping[str, Any]) -> None:
    """Refuse a field the kind does not have, or lacks, by its name alone."""
    known = kind.fields
    if kind.closed and (unknown := set(request) - set(known)):
        raise CallError("wrong_use", f"{kind.name!r} has no field {', '.join(sorted(unknown))}; "
                                     f"it takes {', '.join(sorted(set(known) - {'id', 'kind'}))}")
    _check_given(kind.name, kind.needed_fields, request)
